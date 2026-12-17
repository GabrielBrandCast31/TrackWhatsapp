"""Follow-up programado, em dois tipos, configurados por linha na aba Rastreamento
(`overrides["followup"]`):

* **retorno** — o cliente pede pra chamar depois ("me chama semana que vem").
  Uma frase dessas (ou o atendente agendando no painel do lead, com data e hora)
  programa a(s) mensagem(ns) de retorno.
* **sem_resposta** — o follow-up normal: o atendente falou por ultimo e o cliente
  sumiu. Passado o prazo da 1a mensagem, a sequencia comeca sozinha (so nas
  etapas escolhidas, e so pra conversas depois que isso foi ligado).

Os dois podem levar o lead pra coluna Follow-up do kanban e NAO disparam evento
de conversao. A janela de envio (ex.: 08:00-20:00, so dias uteis) vale pros dois.

A sequencia para quando o cliente responde (no retorno, a resposta logo em
seguida ao pedido — "ok, obrigado" — nao conta) ou quando o lead muda de etapa
(fechou, perdeu, voltou a negociar). So linha da Evolution envia: na Cloud API
texto livre fora da janela de 24h e recusado pela Meta.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import numbers as numbers_service
from app import settings_store
from app.attendance import TZ
from app.db import SessionLocal
from app.models import Contact, FollowupTask, Message, WaNumber
from app.services import rules as rules_engine

log = logging.getLogger(__name__)

KINDS = ("retorno", "sem_resposta")
KIND_LABELS = {"retorno": "Retorno", "sem_resposta": "Follow-up"}
STEPS_MAX = 5
KEYWORDS_MAX = 30
UNITS = {"hours": 3600, "days": 86400}
DIRECTIONS = ("customer", "attendant", "any")
# etapas em que o follow-up de quem parou de responder pode comecar
SILENCE_STAGES = ("novo", "mql", "conversando", "agendado", "compareceu")
# no retorno, resposta do cliente logo depois do pedido ("ok, obrigado") nao cancela
RETORNO_GRACE = timedelta(minutes=30)
INTERVAL_SECONDS = int(os.getenv("FOLLOWUP_POLL_SECONDS", "60"))
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DEFAULTS: dict = {
    "window_start": "08:00",
    "window_end": "20:00",
    "weekdays_only": False,
    "retorno": {
        "enabled": False,
        "keywords": [
            "me chama depois", "pode me chamar", "me retorna", "retorna depois", "falo com voce depois",
            "vou pensar", "semana que vem", "mes que vem", "mais pra frente", "depois te falo",
        ],
        "direction": "customer",
        "move_stage": True,
        "steps": [
            {"delay": 7, "unit": "days",
             "text": "Oi {nome}, tudo bem? Combinamos de retomar a conversa por agora. Posso te ajudar?"},
        ],
    },
    "sem_resposta": {
        "enabled": False,
        "stages": ["conversando", "agendado"],
        "move_stage": True,
        "since": None,
        "steps": [
            {"delay": 1, "unit": "days",
             "text": "Oi {nome}, tudo bem? Conseguiu ver minha última mensagem?"},
            {"delay": 2, "unit": "days",
             "text": "Oi {nome}! Ainda tenho horário/condição para você. Quer que eu reserve?"},
            {"delay": 4, "unit": "days",
             "text": "Oi {nome}, vou encerrar seu atendimento por aqui. Se quiser retomar, é só me chamar 😊"},
        ],
    },
}


# --- configuracao -----------------------------------------------------------------

def config(overrides: dict | None) -> dict:
    raw = dict((overrides or {}).get("followup") or {})
    if "keywords" in raw or "steps" in raw:
        # formato antigo (so retorno, tudo no primeiro nivel)
        raw = {k: raw[k] for k in ("window_start", "window_end", "weekdays_only") if k in raw} | {
            "retorno": {k: raw[k] for k in ("enabled", "keywords", "direction", "steps") if k in raw}
        }
    out = {k: raw.get(k, DEFAULTS[k]) for k in ("window_start", "window_end", "weekdays_only")}
    for kind in KINDS:
        sub = raw.get(kind) or {}
        merged = {**DEFAULTS[kind], **{k: v for k, v in sub.items() if k in DEFAULTS[kind]}}
        merged["steps"] = [dict(s) for s in merged["steps"] or []]
        for key in ("keywords", "stages"):
            if key in merged:
                merged[key] = list(merged[key] or [])
        out[kind] = merged
    return out


def _clean_steps(data: dict, label: str) -> list[dict]:
    steps = []
    for i, step in enumerate(data.get("steps") or [], start=1):
        unit = (step or {}).get("unit") or "days"
        if unit not in UNITS:
            raise ValueError(f"{label}, mensagem {i}: unidade inválida.")
        try:
            delay = int(step.get("delay"))
        except (TypeError, ValueError):
            raise ValueError(f"{label}, mensagem {i}: informe depois de quanto tempo.") from None
        limit = 90 if unit == "days" else 72 * 24
        if not 1 <= delay <= limit:
            raise ValueError(f"{label}, mensagem {i}: entre 1 e {limit} {'dias' if unit == 'days' else 'horas'}.")
        text = str(step.get("text") or "").strip()
        if not text:
            raise ValueError(f"{label}, mensagem {i}: escreva o texto.")
        steps.append({"delay": delay, "unit": unit, "text": text[:1000]})
    if len(steps) > STEPS_MAX:
        raise ValueError(f"{label}: no máximo {STEPS_MAX} mensagens.")
    return steps


def clean_config(data: dict, previous: dict | None = None, now: datetime | None = None) -> dict:
    """Valida o que a tela mandou. Levanta ValueError com a mensagem pro usuario.

    `previous` e a config salva: dela vem o `since` do follow-up de quem parou de
    responder (so conta conversa depois que ele foi ligado, nunca o historico).
    """
    start, end = str(data.get("window_start") or "08:00"), str(data.get("window_end") or "20:00")
    if not _HHMM.match(start) or not _HHMM.match(end) or start >= end:
        raise ValueError("Horário de envio inválido (início antes do fim, formato HH:MM).")
    out: dict = {"window_start": start, "window_end": end, "weekdays_only": bool(data.get("weekdays_only"))}

    ret = data.get("retorno") or {}
    keywords: list[str] = []
    for kw in ret.get("keywords") or []:
        kw = str(kw or "").strip()[:80]
        if kw and rules_engine.normalize(kw) and kw not in keywords:
            keywords.append(kw)
    if len(keywords) > KEYWORDS_MAX:
        raise ValueError(f"Retorno: no máximo {KEYWORDS_MAX} frases.")
    direction = ret.get("direction") or "customer"
    if direction not in DIRECTIONS:
        raise ValueError("Retorno: quem escreve é o cliente, o atendente ou qualquer um.")
    steps = _clean_steps(ret, "Retorno")
    enabled = bool(ret.get("enabled"))
    if enabled and not steps:
        raise ValueError("Retorno: cadastre ao menos uma mensagem para ligar.")
    if enabled and not keywords:
        raise ValueError("Retorno: cadastre ao menos uma frase que pede o retorno.")
    out["retorno"] = {"enabled": enabled, "keywords": keywords, "direction": direction,
                      "move_stage": bool(ret.get("move_stage", True)), "steps": steps}

    sil = data.get("sem_resposta") or {}
    stages = [s for s in SILENCE_STAGES if s in (sil.get("stages") or [])]
    steps = _clean_steps(sil, "Follow-up")
    enabled = bool(sil.get("enabled"))
    if enabled and not steps:
        raise ValueError("Follow-up: cadastre ao menos uma mensagem para ligar.")
    if enabled and not stages:
        raise ValueError("Follow-up: escolha ao menos uma etapa do funil.")
    since = None
    if enabled:
        prev = (previous or {}).get("sem_resposta") or {}
        since = prev.get("since") if prev.get("enabled") and prev.get("since") else None
        since = since or (now or datetime.now(timezone.utc)).isoformat()
    out["sem_resposta"] = {"enabled": enabled, "stages": stages, "move_stage": bool(sil.get("move_stage", True)),
                           "since": since, "steps": steps}
    return out


# --- agenda ---------------------------------------------------------------------------

def _hm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def _utc(stamp: datetime) -> datetime:
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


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


async def cancel(session: AsyncSession, contact_id: int, reason: str, kind: str | None = None) -> int:
    stmt = update(FollowupTask).where(FollowupTask.contact_id == contact_id, FollowupTask.status == "pending")
    if kind == "retorno":
        stmt = stmt.where(or_(FollowupTask.kind == "retorno", FollowupTask.kind.is_(None)))
    elif kind:
        stmt = stmt.where(FollowupTask.kind == kind)
    result = await session.execute(stmt.values(status="canceled", reason=reason))
    return result.rowcount or 0


def _move(contact: Contact, sub: dict, source: str, now: datetime) -> None:
    if sub.get("move_stage", True) and contact.stage not in ("fechado", "perdido", "followup"):
        contact.stage = "followup"
        contact.stage_changed_at = now
        contact.stage_source = "manual" if source == "manual" else "rule"


async def start(
    session: AsyncSession, contact: Contact, cfg: dict, kind: str = "retorno", source: str = "keyword",
    now: datetime | None = None, anchor: datetime | None = None,
) -> list[FollowupTask]:
    """Programa a sequencia do tipo (refaz o que estiver pendente) e, se configurado,
    leva o lead pra Follow-up. `anchor` e de quando conta o prazo da 1a mensagem."""
    now = now or datetime.now(timezone.utc)
    sub = cfg[kind]
    if not sub["steps"]:
        return []
    if contact.id is None:
        await session.flush()
    await cancel(session, contact.id, "substituído por um follow-up novo")
    _move(contact, sub, source, now)
    tasks = []
    when = _utc(anchor) if anchor else now
    for i, step in enumerate(sub["steps"], start=1):
        when = fit_window(max(when + timedelta(seconds=step["delay"] * UNITS[step["unit"]]), now), cfg)
        task = FollowupTask(contact_id=contact.id, wa_number_id=contact.wa_number_id, step=i, kind=kind,
                            expect_stage=contact.stage, text=render(step["text"], contact), due_at=when,
                            source=source, created_at=now)
        session.add(task)
        tasks.append(task)
    return tasks


async def schedule_retorno(
    session: AsyncSession, contact: Contact, cfg: dict, due_at: datetime, text: str, now: datetime | None = None
) -> FollowupTask:
    """Retorno agendado a mao no painel do lead: uma mensagem, na data e hora escolhidas."""
    now = now or datetime.now(timezone.utc)
    await cancel(session, contact.id, "substituído por um retorno novo")
    _move(contact, cfg["retorno"], "manual", now)
    task = FollowupTask(contact_id=contact.id, wa_number_id=contact.wa_number_id, step=1, kind="retorno",
                        expect_stage=contact.stage, text=render(text, contact), due_at=_utc(due_at).astimezone(timezone.utc),
                        source="manual", created_at=now)
    session.add(task)
    return task


async def on_message(
    session: AsyncSession, contact: Contact, overrides: dict | None, text: str | None, direction: str,
    wamid: str | None = None, at: datetime | None = None,
) -> str | None:
    """Chamado a cada mensagem da linha. Devolve "canceled", "started" ou None."""
    at = _utc(at) if at else datetime.now(timezone.utc)
    outcome = None
    if direction == "customer" and contact.id is not None:
        n = await cancel(session, contact.id, "o cliente respondeu", "sem_resposta")
        # retorno: o "ok, obrigado" logo depois do pedido nao cancela
        n += (await session.execute(
            update(FollowupTask)
            .where(FollowupTask.contact_id == contact.id, FollowupTask.status == "pending",
                   or_(FollowupTask.kind == "retorno", FollowupTask.kind.is_(None)),
                   FollowupTask.created_at < at - RETORNO_GRACE)
            .values(status="canceled", reason="o cliente respondeu")
        )).rowcount or 0
        if n:
            outcome = "canceled"
    cfg = config(overrides)
    ret = cfg["retorno"]
    if not ret["enabled"] or not text or contact.stage in ("fechado", "perdido"):
        return outcome
    if ret["direction"] != "any" and ret["direction"] != direction:
        return outcome
    if wamid and (await session.execute(
        select(FollowupTask.id).where(FollowupTask.wamid == wamid).limit(1)
    )).scalar() is not None:
        return outcome  # e a propria mensagem de follow-up voltando pelo webhook
    if any(rules_engine.keyword_matches(kw, text, "exact") for kw in ret["keywords"]):
        await start(session, contact, cfg, "retorno", "keyword", at)
        return "started"
    return outcome


# --- quem parou de responder -------------------------------------------------------------

async def _last_inbound(session: AsyncSession, contact_id: int) -> datetime | None:
    stamp = (await session.execute(
        select(func.max(Message.sent_at)).where(Message.contact_id == contact_id, Message.direction == "in")
    )).scalar()
    return _utc(stamp) if stamp else None


async def detect_silence(session: AsyncSession, number: WaNumber, now: datetime) -> int:
    """Comeca o follow-up de quem o atendente falou por ultimo e nao respondeu.

    Uma sequencia por silencio: se o cliente nao voltou a falar desde a ultima
    sequencia, nao comeca outra (nem se o atendente mandar mais mensagem).
    """
    cfg = config(number.overrides)
    sil = cfg["sem_resposta"]
    if not sil["enabled"] or not sil["steps"] or not sil["stages"] or not sil.get("since"):
        return 0
    try:
        # folga: a hora da mensagem do WhatsApp vem truncada no segundo
        since = _utc(datetime.fromisoformat(sil["since"])) - timedelta(minutes=1)
    except (TypeError, ValueError):
        return 0
    first = timedelta(seconds=sil["steps"][0]["delay"] * UNITS[sil["steps"][0]["unit"]])
    candidates = (
        await session.execute(
            select(Contact).where(
                Contact.wa_number_id == number.id,
                Contact.last_message_from_me.is_(True),
                Contact.last_message_at <= now - first,
                Contact.last_message_at >= since,
                Contact.stage.in_(sil["stages"]),
                Contact.opted_out_at.is_(None),
            ).order_by(Contact.last_message_at).limit(200)
        )
    ).scalars().all()
    started = 0
    for contact in candidates:
        busy = (await session.execute(
            select(FollowupTask.id).where(FollowupTask.contact_id == contact.id, FollowupTask.status == "pending")
            .limit(1)
        )).scalar()
        if busy is not None:
            continue
        last_in = await _last_inbound(session, contact.id)
        done = select(FollowupTask.id).where(FollowupTask.contact_id == contact.id,
                                             FollowupTask.kind == "sem_resposta")
        if last_in is not None:
            done = done.where(FollowupTask.created_at >= last_in)
        if (await session.execute(done.limit(1))).scalar() is not None:
            continue  # ja teve follow-up neste silencio
        await start(session, contact, cfg, "sem_resposta", "silence", now, anchor=contact.last_message_at)
        started += 1
    return started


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
    """Uma rodada do laco de fundo (e o que os testes chamam): comeca o follow-up de
    quem parou de responder e manda o que venceu."""
    from app.services import evolution

    now = now or datetime.now(timezone.utc)
    out = {"started": 0, "sent": 0, "canceled": 0, "errors": 0}
    async with SessionLocal() as session:
        lines = (await session.execute(
            select(WaNumber).where(WaNumber.active.is_(True), WaNumber.channel == "evolution")
        )).scalars().all()
        for number in lines:
            if _can_send(number) is None:
                out["started"] += await detect_silence(session, number, now)
        await session.flush()

        due = (
            await session.execute(
                select(FollowupTask).where(FollowupTask.status == "pending", FollowupTask.due_at <= now)
                .order_by(FollowupTask.due_at).limit(200)
            )
        ).scalars().all()
        global_cfg = await settings_store.load(session)
        for task in due:
            if task.status != "pending":
                continue  # cancelado nesta mesma rodada
            contact = await session.get(Contact, task.contact_id)
            expect = task.expect_stage or "followup"
            if contact is None or contact.stage != expect or contact.stage in ("fechado", "perdido"):
                out["canceled"] += await cancel(session, task.contact_id, "o lead mudou de etapa")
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


def _iso(stamp):
    return _utc(stamp).isoformat() if stamp else None


def serialize(task: FollowupTask) -> dict:
    return {"id": task.id, "kind": task.kind or "retorno", "step": task.step, "text": task.text,
            "due_at": _iso(task.due_at), "status": task.status, "source": task.source, "reason": task.reason,
            "sent_at": _iso(task.sent_at)}


async def next_pending(session: AsyncSession, contact_ids: list[int]) -> dict[int, dict]:
    """Proxima mensagem programada de cada lead (o kanban mostra no card)."""
    out: dict[int, dict] = {}
    for i in range(0, len(contact_ids), 1000):
        rows = (await session.execute(
            select(FollowupTask.contact_id, FollowupTask.kind, FollowupTask.due_at)
            .where(FollowupTask.contact_id.in_(contact_ids[i : i + 1000]), FollowupTask.status == "pending")
            .order_by(FollowupTask.due_at)
        )).all()
        for cid, kind, due in rows:
            out.setdefault(cid, {"kind": kind or "retorno", "due_at": _iso(due)})
    return out
