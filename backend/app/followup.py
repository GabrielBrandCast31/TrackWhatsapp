"""Follow-up programado: o cliente pede pra retornar e a linha retorna sozinha.

Configurado por linha na aba Rastreamento (`overrides["followup"]`):

* frases que indicam "me chama depois" (casadas como as regras de palavra-chave);
* quem escreve a frase (cliente, atendente ou qualquer um);
* a sequencia de mensagens, cada uma X horas/dias depois da anterior;
* a janela de envio (ex.: 08:00-20:00) e, se quiser, so dias uteis.

Quando a frase aparece, o lead vai pra coluna Follow-up do kanban e as mensagens
ficam programadas em `followup_tasks`. NAO dispara evento de conversao.

A sequencia para sozinha quando o cliente responde, ou quando o lead sai da coluna
Follow-up (fechou, perdeu, voltou a negociar). So linha da Evolution envia: na
Cloud API texto livre fora da janela de 24h e recusado pela Meta.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import numbers as numbers_service
from app import settings_store
from app.attendance import TZ
from app.db import SessionLocal
from app.models import Contact, FollowupTask, WaNumber
from app.services import rules as rules_engine

log = logging.getLogger(__name__)

STEPS_MAX = 5
KEYWORDS_MAX = 30
UNITS = {"hours": 3600, "days": 86400}
DIRECTIONS = ("customer", "attendant", "any")
INTERVAL_SECONDS = int(os.getenv("FOLLOWUP_POLL_SECONDS", "60"))
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DEFAULTS: dict = {
    "enabled": False,
    "keywords": [
        "me chama depois", "pode me chamar", "me retorna", "retorna depois", "falo com voce depois",
        "vou pensar", "semana que vem", "mes que vem", "mais pra frente", "depois te falo",
    ],
    "direction": "customer",
    "steps": [
        {"delay": 2, "unit": "days",
         "text": "Oi {nome}, tudo bem? Passando para saber se posso te ajudar a dar continuidade 😊"},
        {"delay": 5, "unit": "days",
         "text": "Oi {nome}! Ainda tenho horário/condição para você. Quer que eu reserve?"},
    ],
    "window_start": "08:00",
    "window_end": "20:00",
    "weekdays_only": False,
}


# --- configuracao -----------------------------------------------------------------

def config(overrides: dict | None) -> dict:
    raw = (overrides or {}).get("followup") or {}
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    out["steps"] = list(out["steps"] or [])
    out["keywords"] = list(out["keywords"] or [])
    return out


def clean_config(data: dict) -> dict:
    """Valida o que a tela mandou. Levanta ValueError com a mensagem pro usuario."""
    keywords = []
    for kw in data.get("keywords") or []:
        kw = str(kw or "").strip()[:80]
        if kw and rules_engine.normalize(kw) and kw not in keywords:
            keywords.append(kw)
    if len(keywords) > KEYWORDS_MAX:
        raise ValueError(f"No máximo {KEYWORDS_MAX} frases.")
    direction = data.get("direction") or "customer"
    if direction not in DIRECTIONS:
        raise ValueError("Quem escreve: cliente, atendente ou qualquer um.")
    steps = []
    for i, step in enumerate(data.get("steps") or [], start=1):
        unit = (step or {}).get("unit") or "days"
        if unit not in UNITS:
            raise ValueError(f"Mensagem {i}: unidade inválida.")
        try:
            delay = int(step.get("delay"))
        except (TypeError, ValueError):
            raise ValueError(f"Mensagem {i}: informe depois de quanto tempo.") from None
        limit = 90 if unit == "days" else 72 * 24
        if not 1 <= delay <= limit:
            raise ValueError(f"Mensagem {i}: entre 1 e {limit} {'dias' if unit == 'days' else 'horas'}.")
        text = str(step.get("text") or "").strip()
        if not text:
            raise ValueError(f"Mensagem {i}: escreva o texto.")
        steps.append({"delay": delay, "unit": unit, "text": text[:1000]})
    if len(steps) > STEPS_MAX:
        raise ValueError(f"No máximo {STEPS_MAX} mensagens na sequência.")
    start, end = str(data.get("window_start") or "08:00"), str(data.get("window_end") or "20:00")
    if not _HHMM.match(start) or not _HHMM.match(end) or start >= end:
        raise ValueError("Horário de envio inválido (início antes do fim, formato HH:MM).")
    enabled = bool(data.get("enabled"))
    if enabled and not steps:
        raise ValueError("Cadastre ao menos uma mensagem para ligar o follow-up.")
    if enabled and not keywords:
        raise ValueError("Cadastre ao menos uma frase que inicia o follow-up.")
    return {"enabled": enabled, "keywords": keywords, "direction": direction, "steps": steps,
            "window_start": start, "window_end": end, "weekdays_only": bool(data.get("weekdays_only"))}


# --- agenda ---------------------------------------------------------------------------

def _hm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def fit_window(when: datetime, cfg: dict) -> datetime:
    """Empurra o horario pra dentro da janela de envio (e pra dia util, se pedido)."""
    local = when.astimezone(TZ)
    start, end = _hm(cfg["window_start"]), _hm(cfg["window_end"])
    for _ in range(10):
        if cfg.get("weekdays_only") and local.weekday() >= 5:
            local = datetime.combine(local.date() + timedelta(days=7 - local.weekday()), start, TZ)
            continue
        if local.time() < start:
            local = datetime.combine(local.date(), start, TZ)
        elif local.time() >= end:
            local = datetime.combine(local.date() + timedelta(days=1), start, TZ)
            continue
        break
    return local.astimezone(timezone.utc)


def render(text: str, contact: Contact) -> str:
    first = (contact.name or "").strip().split(" ")[0]
    if not first:
        text = re.sub(r"[ \t]*\{nome\}", "", text)
    return text.replace("{nome}", first)


async def cancel(session: AsyncSession, contact_id: int, reason: str) -> int:
    result = await session.execute(
        update(FollowupTask)
        .where(FollowupTask.contact_id == contact_id, FollowupTask.status == "pending")
        .values(status="canceled", reason=reason)
    )
    return result.rowcount or 0


async def start(
    session: AsyncSession, contact: Contact, cfg: dict, source: str = "keyword", now: datetime | None = None
) -> list[FollowupTask]:
    """Programa a sequencia (refaz a que estiver pendente) e leva o lead pra Follow-up."""
    now = now or datetime.now(timezone.utc)
    if not cfg["steps"]:
        return []
    if contact.id is None:
        await session.flush()
    await cancel(session, contact.id, "substituído por um follow-up novo")
    if contact.stage not in ("fechado", "perdido", "followup"):
        contact.stage = "followup"
        contact.stage_changed_at = now
        contact.stage_source = "rule" if source == "keyword" else "manual"
    tasks = []
    when = now
    for i, step in enumerate(cfg["steps"], start=1):
        when = fit_window(when + timedelta(seconds=step["delay"] * UNITS[step["unit"]]), cfg)
        task = FollowupTask(contact_id=contact.id, wa_number_id=contact.wa_number_id, step=i,
                            text=render(step["text"], contact), due_at=when, source=source)
        session.add(task)
        tasks.append(task)
    return tasks


async def on_message(
    session: AsyncSession, contact: Contact, overrides: dict | None, text: str | None, direction: str,
    wamid: str | None = None, at: datetime | None = None,
) -> str | None:
    """Chamado a cada mensagem da linha. Devolve "canceled", "started" ou None."""
    outcome = None
    if direction == "customer" and contact.id is not None:
        if await cancel(session, contact.id, "o cliente respondeu"):
            outcome = "canceled"
    cfg = config(overrides)
    if not cfg["enabled"] or not text or contact.stage in ("fechado", "perdido"):
        return outcome
    if cfg["direction"] != "any" and cfg["direction"] != direction:
        return outcome
    if wamid and (await session.execute(
        select(FollowupTask.id).where(FollowupTask.wamid == wamid).limit(1)
    )).scalar() is not None:
        return outcome  # e a propria mensagem de follow-up voltando pelo webhook
    if any(rules_engine.keyword_matches(kw, text, "exact") for kw in cfg["keywords"]):
        await start(session, contact, cfg, "keyword", at)
        return "started"
    return outcome


# --- envio ------------------------------------------------------------------------------

def _can_send(number: WaNumber | None) -> str | None:
    if number is None or not number.active:
        return "linha removida ou pausada"
    if number.channel != "evolution":
        return "só linha da Evolution envia follow-up (a Cloud API recusa texto fora da janela de 24h)"
    if (number.evo_state or "").lower() not in ("open", "connected"):
        return "linha desconectada"
    return None


async def tick(now: datetime | None = None) -> dict:
    """Manda o que venceu. Uma rodada do laco de fundo (e o que os testes chamam)."""
    from app.services import evolution

    now = now or datetime.now(timezone.utc)
    out = {"sent": 0, "canceled": 0, "errors": 0}
    async with SessionLocal() as session:
        due = (
            await session.execute(
                select(FollowupTask).where(FollowupTask.status == "pending", FollowupTask.due_at <= now)
                .order_by(FollowupTask.due_at).limit(200)
            )
        ).scalars().all()
        global_cfg = await settings_store.load(session)
        for task in due:
            if task.status != "pending":
                continue  # cancelado nesta mesma rodada (lead saiu do follow-up)
            contact = await session.get(Contact, task.contact_id)
            if contact is None or contact.stage != "followup":
                out["canceled"] += await cancel(session, task.contact_id, "o lead saiu da coluna Follow-up")
                continue
            number = await session.get(WaNumber, task.wa_number_id) if task.wa_number_id else None
            problem = _can_send(number)
            if not problem and (not contact.wa_id or contact.wa_id == contact.wa_lid):
                problem = "conversa sem telefone conhecido"
            if problem:
                task.status, task.reason = "error", problem
                out["errors"] += 1
                continue
            try:
                body = await evolution.send_text(numbers_service.effective_cfg(global_cfg, number), contact.wa_id, task.text)
            except Exception as exc:  # noqa: BLE001 — o motivo vai pra tela do lead
                task.status, task.reason = "error", str(exc)[:300]
                out["errors"] += 1
                continue
            task.status, task.sent_at = "sent", now
            task.wamid = evolution.first_message_id(body)
            out["sent"] += 1
        await session.commit()
    return out


async def watch() -> None:
    """Laco de fundo: olha a fila a cada minuto. Nunca morre por erro de uma rodada."""
    if INTERVAL_SECONDS <= 0:
        log.info("follow-up programado desligado (FOLLOWUP_POLL_SECONDS=0)")
        return
    await asyncio.sleep(15)
    while True:
        try:
            result = await tick()
            if any(result.values()):
                log.info("follow-up: %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("falha na rodada do follow-up")
        await asyncio.sleep(INTERVAL_SECONDS)


def serialize(task: FollowupTask) -> dict:
    def iso(stamp):
        if stamp is None:
            return None
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).isoformat()

    return {"id": task.id, "step": task.step, "text": task.text, "due_at": iso(task.due_at), "status": task.status,
            "source": task.source, "reason": task.reason, "sent_at": iso(task.sent_at)}
