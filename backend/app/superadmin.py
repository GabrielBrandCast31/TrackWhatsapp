"""Super admin: visao de todos os clientes e o relatorio no WhatsApp do dono.

Cada linha (`WaNumber`) e um cliente conectado. O dono da plataforma quer saber,
sem abrir o painel, quais estao no ar e quanto cada um esta recebendo. Daqui sai:

* `overview`     — o retrato de todas as linhas (estado, leads, quem tem acesso);
* `build_report` — esse retrato em texto de WhatsApp;
* `send_report`  — manda pro numero configurado, por uma linha da Evolution;
* `watch`        — laco de fundo: relatorio diario na hora marcada e alerta quando
                   uma linha cai ou volta;
* `alert_conversion` — aviso na hora quando um cliente dispara evento de conversao
                   (liga/desliga em `alert_on_conversion`).

A config mora em `settings` sob a chave propria `superadmin` (nao se mistura com a
config da plataforma). O envio sai sempre por linha da Evolution: a Cloud API so
aceita texto livre dentro da janela de 24h, entao nao serve pra aviso espontaneo.
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import numbers as numbers_service
from app import phones, settings_store
from app.attendance import TZ
from app.db import SessionLocal
from app.models import Contact, Setting, User, UserNumber, WaNumber
from app.services import evolution

log = logging.getLogger(__name__)

SETTINGS_KEY = "superadmin"
# status do ultimo aviso de evento fica numa chave propria: o aviso roda em
# segundo plano e nunca pode regravar (com leitura velha) a config editavel
ALERT_STATUS_KEY = "superadmin_conversion_alert"

DEFAULTS: dict = {
    "report_phone": "",          # so digitos, com DDI: 5511999998888
    # linha da Evolution que envia. SO ela: nunca cai pra outra linha, porque as
    # outras sao de clientes e o aviso apareceria no WhatsApp deles
    "sender_number_id": None,
    "daily_enabled": False,
    "daily_time": "08:00",       # no fuso APP_TIMEZONE
    "alert_on_disconnect": True,
    "alert_on_conversion": False,   # aviso a cada evento de conversao disparado
    "alert_include_tests": False,   # tambem os eventos de teste (teste rapido, regra de teste)
    "last_daily_date": None,     # dia (ISO) do ultimo relatorio diario — nao repete
    "last_sent_at": None,
    "last_error": None,
}
EDITABLE = (
    "report_phone", "sender_number_id", "daily_enabled", "daily_time", "alert_on_disconnect",
    "alert_on_conversion", "alert_include_tests",
)

# quanto tempo entre duas olhadas do laco. 0 desliga (util em teste)
INTERVAL_SECONDS = int(os.getenv("SUPER_REPORT_POLL_SECONDS", "60"))
# o monitor de estado zera `evo_state` num unico timeout da Evolution: so avisa
# que caiu depois de tantas olhadas seguidas fora do ar, pra nao alertar soluco.
DOWN_ROUNDS = 3

CONNECTED_STATES = ("open", "connected")


class ReportError(Exception):
    pass


# --- config ------------------------------------------------------------------

async def load_settings(session: AsyncSession) -> dict:
    row = await session.get(Setting, SETTINGS_KEY)
    cfg = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        cfg.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    status = await session.get(Setting, ALERT_STATUS_KEY)
    cfg["last_conversion_alert"] = status.value if status and isinstance(status.value, dict) else None
    return cfg


async def _store_alert_status(session: AsyncSession, status: dict) -> None:
    row = await session.get(Setting, ALERT_STATUS_KEY)
    if row is None:
        session.add(Setting(key=ALERT_STATUS_KEY, value=status))
    else:
        row.value = status
    await session.commit()


async def _store(session: AsyncSession, patch: dict) -> dict:
    row = await session.get(Setting, SETTINGS_KEY)
    if row is None:
        row = Setting(key=SETTINGS_KEY, value={})
        session.add(row)
    row.value = {**(row.value or {}), **patch}  # dict novo: o JSON so grava se o objeto mudar
    await session.commit()
    return await load_settings(session)


def normalize_phone(value: str | None) -> str:
    """'(11) 99999-8888' -> '5511999998888'. Vazio continua vazio (desliga o envio)."""
    if not (value or "").strip():
        return ""
    e164 = phones.to_e164(value)
    if e164 is None:
        raise ReportError("Número inválido. Use DDI + DDD + número, ex.: 55 11 99999-8888.")
    return phones.digits(e164)


async def save_settings(session: AsyncSession, patch: dict) -> dict:
    clean: dict = {}
    for key in EDITABLE:
        if key not in patch:
            continue
        value = patch[key]
        if key == "report_phone":
            value = normalize_phone(value)
        elif key == "daily_time":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value or "")):
                raise ReportError("Horário inválido. Use HH:MM, ex.: 08:00.")
        elif key == "sender_number_id":
            if value is not None:
                number = await session.get(WaNumber, int(value))
                if number is None or number.channel != "evolution":
                    raise ReportError("A linha de envio precisa ser uma linha da Evolution.")
                value = number.id
        else:
            value = bool(value)
        clean[key] = value
    return await _store(session, clean)


# --- visao geral -------------------------------------------------------------

def is_connected(number: WaNumber) -> bool:
    if not number.active:
        return False
    if number.channel == "evolution":
        return (number.evo_state or "").lower() in CONNECTED_STATES
    # Cloud API nao tem sessao que cai: esta no ar se tem token e o ultimo teste passou
    return bool(number.access_token) and not number.last_error


def _phone_of(number: WaNumber) -> str | None:
    if number.display_phone_number:
        return number.display_phone_number
    owner = phones.digits((number.evo_owner_jid or "").split("@")[0].split(":")[0])
    return f"+{owner}" if owner else None


async def _lead_counts(session: AsyncSession, since: datetime | None = None) -> dict[int, int]:
    stmt = select(Contact.wa_number_id, func.count(Contact.id)).group_by(Contact.wa_number_id)
    if since is not None:
        stmt = stmt.where(Contact.created_at >= since)
    return {nid: total for nid, total in (await session.execute(stmt)).all() if nid is not None}


async def overview(session: AsyncSession) -> dict:
    """Todas as linhas da plataforma, sem escopo de usuario — e a visao do dono."""
    now = datetime.now(timezone.utc)
    # meia-noite local, de volta em UTC: o SQLite guarda sem fuso e compara cru
    today_start = (
        now.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    )

    total = await _lead_counts(session)
    today = await _lead_counts(session, today_start)
    week = await _lead_counts(session, today_start - timedelta(days=6))
    last_message = dict(
        (
            await session.execute(
                select(Contact.wa_number_id, func.max(Contact.last_message_at)).group_by(Contact.wa_number_id)
            )
        ).all()
    )
    owners: dict[int, list[str]] = {}
    for number_id, username, name in (
        await session.execute(
            select(UserNumber.wa_number_id, User.username, User.name)
            .join(User, User.id == UserNumber.user_id)
            .where(User.active.is_(True))
            .order_by(User.username)
        )
    ).all():
        owners.setdefault(number_id, []).append(name or username)

    lines = []
    for n in await numbers_service.list_numbers(session):
        lines.append(
            {
                "id": n.id,
                "label": n.label,
                "channel": n.channel,
                "instance": n.evo_instance,
                "phone": _phone_of(n),
                "profile_name": n.verified_name,
                "active": n.active,
                "state": n.evo_state if n.channel == "evolution" else None,
                "connected": is_connected(n),
                "last_error": n.last_error,
                "last_checked_at": n.last_checked_at,
                "users": owners.get(n.id, []),
                "leads_total": total.get(n.id, 0),
                "leads_today": today.get(n.id, 0),
                "leads_7d": week.get(n.id, 0),
                "last_message_at": last_message.get(n.id),
            }
        )
    # quem precisa de atencao primeiro: ativa e fora do ar, depois conectadas, depois pausadas
    lines.sort(key=lambda l: (not l["active"], l["connected"], l["label"].lower()))

    live = [l for l in lines if l["active"]]
    return {
        "generated_at": now,
        "lines": lines,
        "totals": {
            "lines": len(lines),
            "active": len(live),
            "connected": sum(1 for l in live if l["connected"]),
            "disconnected": sum(1 for l in live if not l["connected"]),
            "leads_today": sum(l["leads_today"] for l in lines),
            "leads_7d": sum(l["leads_7d"] for l in lines),
            "leads_total": sum(l["leads_total"] for l in lines),
        },
    }


# --- texto -------------------------------------------------------------------

def _line_text(line: dict) -> str:
    head = f"*{line['label']}*" + (f" ({line['phone']})" if line["phone"] else "")
    leads = f"leads: {line['leads_today']} hoje · {line['leads_7d']} em 7 dias"
    return f"{head}\n   {leads}"


def build_report(data: dict) -> str:
    """O retrato em texto de WhatsApp (negrito com asterisco)."""
    t = data["totals"]
    stamp = data["generated_at"].astimezone(TZ).strftime("%d/%m/%Y %H:%M")
    live = [l for l in data["lines"] if l["active"]]
    down = [l for l in live if not l["connected"]]
    up = [l for l in live if l["connected"]]
    paused = [l for l in data["lines"] if not l["active"]]

    parts = [
        f"📊 *Visão geral dos clientes*\n{stamp}",
        f"🟢 Conectados: {t['connected']} de {t['active']}\n"
        f"🔴 Fora do ar: {t['disconnected']}\n"
        f"👥 Leads: {t['leads_today']} hoje · {t['leads_7d']} em 7 dias",
    ]
    if down:
        rows = []
        for l in down:
            reason = (l["last_error"] or l["state"] or "sem resposta").strip()
            rows.append(f"{_line_text(l)}\n   motivo: {reason[:120]}")
        parts.append("🔴 *FORA DO AR*\n" + "\n".join(rows))
    if up:
        parts.append("🟢 *CONECTADOS*\n" + "\n".join(_line_text(l) for l in up))
    if paused:
        parts.append("⏸ *Pausados:* " + ", ".join(l["label"] for l in paused))
    if not data["lines"]:
        parts.append("Nenhuma linha cadastrada ainda.")
    return "\n\n".join(parts)


def build_alert(went_down: list[str], came_back: list[str]) -> str:
    parts = []
    if went_down:
        parts.append("🔴 *Linha fora do ar*\n" + "\n".join(f"• {label}" for label in went_down))
    if came_back:
        parts.append("🟢 *Linha reconectada*\n" + "\n".join(f"• {label}" for label in came_back))
    return "\n\n".join(parts)


# --- envio -------------------------------------------------------------------

def _can_send(number: WaNumber) -> bool:
    return (
        number.channel == "evolution"
        and number.active
        and bool(number.evo_instance)
        and (number.evo_state or "").lower() in CONNECTED_STATES
    )


async def pick_sender(session: AsyncSession, cfg: dict) -> WaNumber:
    """A linha de envio escolhida pelo super admin — e somente ela.

    Sem reserva de proposito: as outras linhas sao de clientes. Se a escolhida
    estiver fora do ar, o aviso NAO sai (e o motivo fica na tela), em vez de sair
    pelo WhatsApp de um cliente.
    """
    if cfg.get("sender_number_id") is None:
        raise ReportError("Escolha a linha que envia os avisos (a sua linha, não a de um cliente).")
    sender = await session.get(WaNumber, cfg["sender_number_id"])
    if sender is None:
        raise ReportError("A linha que envia os avisos foi apagada — escolha outra.")
    if not _can_send(sender):
        raise ReportError(
            f"A linha que envia ({sender.label}) está fora do ar — o aviso não foi enviado "
            "(nunca sai pela linha de um cliente)."
        )
    return sender


async def send_text(session: AsyncSession, text: str, cfg: dict | None = None) -> dict:
    """Manda `text` pro numero do super admin. Devolve por qual linha saiu."""
    cfg = cfg or await load_settings(session)
    to = cfg.get("report_phone") or ""
    if not to:
        raise ReportError("Cadastre o número que recebe o relatório antes de enviar.")
    sender = await pick_sender(session, cfg)
    line_cfg = numbers_service.effective_cfg(await settings_store.load(session), sender)
    try:
        await evolution.send_text(line_cfg, to, text)
    except Exception as exc:  # noqa: BLE001 — erro da Evolution ou de rede, tanto faz
        raise ReportError(f"A linha {sender.label} não conseguiu enviar: {exc}") from exc
    return {"to": to, "sender_id": sender.id, "sender_label": sender.label}


async def send_report(session: AsyncSession) -> dict:
    """Relatorio agora. Guarda quando saiu — ou por que nao saiu — pra tela mostrar."""
    try:
        result = await send_text(session, build_report(await overview(session)))
    except ReportError as exc:
        await _store(session, {"last_error": str(exc)})
        raise
    await _store(session, {"last_sent_at": datetime.now(timezone.utc).isoformat(), "last_error": None})
    return result


# --- aviso de evento de conversao ---------------------------------------------

SOURCE_LABELS = {
    "manual": "manual (botão)",
    "rule": "regra de palavra-chave",
    "auto": "automático no 1º contato",
    "teste_rapido": "teste rápido",
    "etapa": "venda fechada no funil (automático)",
}
DEST_LABELS = {
    "meta_capi": "Meta (WABA)",
    "meta_capi_page": "Meta (page_id)",
    "google_ads": "Google Ads",
    "webhook": "Webhook",
}

# tarefas em andamento: guardar a referencia impede o coletor de lixo de cancelar
_pending: set[asyncio.Task] = set()


def build_conversion_alert(conv, contact: Contact, number: WaNumber | None, campaign=None, rule=None) -> str:
    from app.services.meta_capi import MESSAGING_EVENT_NAMES

    sent = MESSAGING_EVENT_NAMES.get(conv.event_name, conv.event_name)
    event = conv.event_name if sent == conv.event_name else f"{conv.event_name} ({sent})"
    who = contact.name or "sem nome"
    phone = contact.phone_e164 or phones.to_e164(contact.wa_id) or contact.wa_id
    when = (conv.created_at or datetime.now(timezone.utc))
    when = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(TZ)

    lines = [
        f"🎯 *Evento disparado{' (teste)' if conv.is_test else ''}*",
        f"Cliente: *{number.label if number else 'sem linha'}*",
        f"Evento: {event}",
        f"Lead: {who} · {phone}",
    ]
    if conv.value is not None:
        amount = f"{conv.value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        lines.append(f"Valor: {'R$' if (conv.currency or 'BRL') == 'BRL' else conv.currency} {amount}")
    origin = SOURCE_LABELS.get(conv.source, conv.source)
    if rule is not None:
        origin += f" — “{rule.keyword}”"
    lines.append(f"Origem: {origin}")
    if campaign is not None and (campaign.campaign_name or campaign.ad_name):
        lines.append(f"Anúncio: {' / '.join(x for x in (campaign.campaign_name, campaign.ad_name) if x)}")
    elif contact.ctwa_clid:
        lines.append("Anúncio: Click to WhatsApp")
    for d in conv.dispatches or []:
        label = DEST_LABELS.get(d.destination, d.destination)
        if d.status == "ok":
            lines.append(f"✅ {label}: aceito")
        else:
            lines.append(f"❌ {label}: {(d.error or d.status or 'falhou')[:140]}")
    lines.append(when.strftime("%d/%m %H:%M"))
    return "\n".join(lines)


async def _send_conversion_alert(conversion_id: int) -> None:
    from sqlalchemy.orm import selectinload

    from app.models import AdCampaign, Conversion, KeywordRule

    async with SessionLocal() as session:
        cfg = await load_settings(session)
        conv = (
            await session.execute(
                select(Conversion)
                .options(selectinload(Conversion.dispatches), selectinload(Conversion.contact))
                .where(Conversion.id == conversion_id)
            )
        ).scalar_one_or_none()
        if conv is None or conv.contact is None:
            return
        contact = conv.contact
        number = await session.get(WaNumber, contact.wa_number_id) if contact.wa_number_id else None
        campaign = await session.get(AdCampaign, contact.source_id) if contact.source_id else None
        rule = await session.get(KeywordRule, conv.rule_id) if conv.rule_id else None
        text = build_conversion_alert(conv, contact, number, campaign, rule)
        now = datetime.now(timezone.utc).isoformat()
        try:
            await send_text(session, text, cfg)
            await _store_alert_status(session, {"at": now, "ok": True, "error": None})
        except Exception as exc:  # noqa: BLE001 — o aviso nunca derruba nada
            log.warning("aviso de evento %s nao saiu: %s", conversion_id, exc)
            await _store_alert_status(session, {"at": now, "ok": False, "error": str(exc)[:300]})


async def alert_conversion(session: AsyncSession, conv) -> bool:
    """Agenda o aviso no WhatsApp do dono, se ligado. Nao espera o envio.

    Nao avisa conversao do proprio numero que recebe o aviso: a mensagem de aviso
    entra como conversa na linha que envia e poderia casar com uma regra — sem
    isso, um aviso geraria outro.
    """
    cfg = await load_settings(session)
    if not cfg.get("alert_on_conversion") or not cfg.get("report_phone"):
        return False
    if conv.is_test and not cfg.get("alert_include_tests"):
        return False
    contact = await session.get(Contact, conv.contact_id)
    if contact is None:
        return False
    if phones.digits(contact.phone_e164 or contact.wa_id or "") == cfg["report_phone"]:
        return False
    task = asyncio.create_task(_send_conversion_alert(conv.id))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return True


# --- laco de fundo -----------------------------------------------------------

def daily_due(cfg: dict, now_local: datetime) -> bool:
    """Passou da hora marcada e o relatorio de hoje ainda nao saiu?"""
    if not cfg.get("daily_enabled") or not cfg.get("report_phone"):
        return False
    if cfg.get("last_daily_date") == now_local.date().isoformat():
        return False
    return now_local.strftime("%H:%M") >= (cfg.get("daily_time") or "08:00")


class StateTracker:
    """Acha quem caiu e quem voltou entre uma olhada e outra.

    A primeira olhada so tira a foto: linha que ja estava fora do ar quando o
    backend subiu nao vira alerta (ela aparece no relatorio).
    """

    def __init__(self, down_rounds: int = DOWN_ROUNDS):
        self.down_rounds = down_rounds
        self._alerted: dict[int, bool] = {}   # linha -> o dono ja foi avisado de que caiu
        self._misses: dict[int, int] = {}
        self._primed = False

    def update(self, states: dict[int, tuple[str, bool]]) -> tuple[list[str], list[str]]:
        """`states`: linha ativa -> (rotulo, conectada). Devolve (cairam, voltaram)."""
        went_down: list[str] = []
        came_back: list[str] = []
        for number_id, (label, connected) in states.items():
            if not self._primed or number_id not in self._alerted:
                # baseline: assume avisado se ja nasceu caida
                self._alerted[number_id] = not connected
                self._misses[number_id] = 0
                continue
            if connected:
                self._misses[number_id] = 0
                if self._alerted[number_id]:
                    self._alerted[number_id] = False
                    came_back.append(label)
                continue
            self._misses[number_id] += 1
            if not self._alerted[number_id] and self._misses[number_id] >= self.down_rounds:
                self._alerted[number_id] = True
                went_down.append(label)
        # linha apagada ou pausada sai do radar
        for gone in set(self._alerted) - set(states):
            self._alerted.pop(gone, None)
            self._misses.pop(gone, None)
        self._primed = True
        return went_down, came_back


async def tick(tracker: StateTracker) -> None:
    async with SessionLocal() as session:
        cfg = await load_settings(session)
        states = {
            n.id: (n.label, is_connected(n))
            for n in await numbers_service.list_numbers(session, only_active=True)
        }
        went_down, came_back = tracker.update(states)
        if (went_down or came_back) and cfg.get("alert_on_disconnect") and cfg.get("report_phone"):
            try:
                await send_text(session, build_alert(went_down, came_back), cfg)
            except ReportError as exc:
                log.warning("alerta do super admin nao saiu: %s", exc)
                await _store(session, {"last_error": str(exc)})

        now_local = datetime.now(TZ)
        if daily_due(cfg, now_local):
            # marca o dia ANTES de enviar: se o envio falhar, nao tenta de minuto em minuto
            await _store(session, {"last_daily_date": now_local.date().isoformat()})
            try:
                await send_report(session)
                log.info("relatorio diario do super admin enviado")
            except ReportError as exc:
                log.warning("relatorio diario do super admin nao saiu: %s", exc)


async def watch() -> None:
    """Laco de fundo. Nunca morre por erro de uma rodada — so registra e segue."""
    if INTERVAL_SECONDS <= 0:
        log.info("relatorio do super admin desligado (SUPER_REPORT_POLL_SECONDS=0)")
        return
    tracker = StateTracker()
    # deixa o monitor de estado rodar primeiro: sem ele `evo_state` pode estar velho
    await asyncio.sleep(20)
    while True:
        try:
            await tick(tracker)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("falha na rodada do relatorio do super admin")
        await asyncio.sleep(INTERVAL_SECONDS)
