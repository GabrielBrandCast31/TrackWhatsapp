"""CRM por linha: as conversas daquele numero, com etapa, nota e disparo.

O registro do CRM e a propria conversa (`contacts`) — nao existe uma tabela de
"card" paralela que pudesse divergir do que aconteceu no chat. Quem chegou pelo
anuncio, quem chegou sozinho e quem veio do historico da instancia aparecem na
mesma lista, distinguidos por `origin` e pela atribuicao.

As tres visualizacoes da tela (kanban, lista e caixa de entrada) consomem os
MESMOS endpoints: o que muda e a ordenacao e o que cada uma pede de detalhe.
"""

import logging
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import access
from app import campaigns as campaigns_service
from app import funnel as funnel_service
from app import journey as journey_service
from app import crm as crm_service
from app import crm_search, reports
from app import followup as followup_service
from app.attendance import TZ as attendance_tz
from app.firing import close_events_config, fire_on_close, fire_on_quote
from app.services import rules as rules_engine
from app import media as media_service
from app import numbers as numbers_service
from app import settings_store
from app.db import get_session
from app.evolution_ingest import ad_referral, apply_ad_attribution, is_from_me
from app.models import CONTACT_STAGES, AdCampaign, Contact, Conversion, FollowupTask, Message, WaNumber, WebhookLog
from app.services import evolution, meta_ads

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/crm", tags=["crm"])

STAGE_LABELS = funnel_service.LABELS


def serialize(
    contact: Contact,
    conversions: int = 0,
    campaign: AdCampaign | None = None,
    cfg: dict | None = None,
    conversion_value: float = 0.0,
    next_followup: dict | None = None,
) -> dict:
    return {
        "id": contact.id,
        "wa_id": contact.wa_id,
        "wa_lid": contact.wa_lid,
        "wa_number_id": contact.wa_number_id,
        "phone_e164": contact.phone_e164,
        "name": contact.name,
        "profile_pic_url": contact.profile_pic_url,
        "stage": contact.stage,
        "stage_source": contact.stage_source,
        # quando o lead alcancou cada etapa do funil
        "milestones": {
            "mql": contact.mql_at,
            "conversando": contact.conversation_at,
            "agendado": contact.scheduled_at,
            "compareceu": contact.attended_at,
            "fechado": contact.closed_at,
            "perdido": contact.lost_at,
        },
        "deal_value": contact.deal_value,
        "quote_value": contact.quote_value,
        # soma do valor das conversoes disparadas (sem as de teste): o kanban mostra
        # no card e soma na coluna
        "conversion_value": round(conversion_value or 0.0, 2),
        # proxima mensagem de retorno/follow-up programada (o card do kanban mostra)
        "next_followup": next_followup,
        "note": contact.note,
        "origin": contact.origin,
        "unread_count": contact.unread_count or 0,
        "last_message_at": contact.last_message_at,
        "last_message_body": contact.last_message_body,
        "last_message_from_me": contact.last_message_from_me,
        "first_message": contact.first_message,
        "created_at": contact.created_at,
        "last_seen_at": contact.last_seen_at,
        "synced_at": contact.synced_at,
        "conversions": conversions,
        "attribution": {
            "ctwa_clid": contact.ctwa_clid,
            "ad_id": contact.source_id,
            "source_type": contact.source_type,
            "source_url": contact.source_url,
            "ad_headline": contact.ad_headline,
            "ad_body": contact.ad_body,
            "ad_source_app": contact.ad_source_app,
            "gclid": contact.gclid,
            "wbraid": contact.wbraid,
            "gbraid": contact.gbraid,
            "utm": contact.utm or {},
        },
        "attributable_meta": bool(contact.ctwa_clid),
        "attributable_google": bool(contact.gclid or contact.wbraid or contact.gbraid),
        # etiqueta "de onde veio": canal, campanha, objetivo e o evento que ele pede
        "source": campaigns_service.lead_source(contact, campaign, cfg),
        # referencia a jornada do site (TL_ID, first/last touch, metodo do match)
        "journey": journey_service.contact_journey_fields(contact),
    }


class _CfgCache:
    """Config efetiva por linha, carregada uma vez por requisicao."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.global_cfg: dict | None = None
        self.by_number: dict[int | None, dict] = {}

    async def get(self, number_id: int | None) -> dict:
        if number_id not in self.by_number:
            if self.global_cfg is None:
                self.global_cfg = await settings_store.load(self.session)
            number = await self.session.get(WaNumber, number_id) if number_id is not None else None
            self.by_number[number_id] = numbers_service.effective_cfg(self.global_cfg, number)
        return self.by_number[number_id]


async def _conversion_values(session: AsyncSession, contact_ids: list[int]) -> dict[int, float]:
    """Valor total das conversoes de cada contato — so as reais (teste fica de fora)."""
    out: dict[int, float] = {}
    for i in range(0, len(contact_ids), 1000):
        chunk = contact_ids[i : i + 1000]
        rows = await session.execute(
            select(Conversion.contact_id, func.sum(Conversion.value))
            .where(Conversion.contact_id.in_(chunk), Conversion.is_test.is_(False), Conversion.value > 0)
            .group_by(Conversion.contact_id)
        )
        out.update({cid: float(total or 0) for cid, total in rows.all()})
    return out


async def _serialize_many(session: AsyncSession, rows, counts: dict | None = None) -> list[dict]:
    """Serializa varias conversas com uma consulta so de campanha.

    Anuncio que ainda nao tem campanha no cache e mandado resolver em segundo
    plano: a lista responde na hora, e a etiqueta aparece na proxima leitura.
    """
    counts = counts or {}
    rows = list(rows)
    known = await campaigns_service.campaigns_for(session, (c.source_id for c in rows))
    values = await _conversion_values(session, [c.id for c in rows])
    upcoming = await followup_service.next_pending(session, [c.id for c in rows])
    cache = _CfgCache(session)
    out = []
    pending: dict[int | None, set[str]] = {}
    for c in rows:
        cfg = await cache.get(c.wa_number_id)
        out.append(serialize(c, counts.get(c.id, 0), known.get(c.source_id or ""), cfg, values.get(c.id, 0.0),
                             upcoming.get(c.id)))
        if c.source_id and c.source_id not in known:
            pending.setdefault(c.wa_number_id, set()).add(c.source_id)
    for number_id, ad_ids in pending.items():
        campaigns_service.schedule_resolve(await cache.get(number_id), ad_ids)
    return out


async def _require_number(session: AsyncSession, number_id: int) -> WaNumber:
    access.ensure_number(number_id)
    number = await session.get(WaNumber, number_id)
    if number is None:
        raise HTTPException(status_code=404, detail="Linha não encontrada.")
    return number


async def _cfg(session: AsyncSession, number: WaNumber) -> dict:
    return numbers_service.effective_cfg(await settings_store.load(session), number)


class SendListIn(BaseModel):
    to: str = Field(default="", max_length=40)
    text: str = Field(min_length=1, max_length=6000)


@router.get("/numbers/{number_id}/send-list")
async def send_list_target(number_id: int, session: AsyncSession = Depends(get_session)):
    """Numero padrao para mandar a lista exportada: o da propria linha."""
    from app.forms import line_phone

    number = await _require_number(session, number_id)
    return {"phone": line_phone(number), "can_send": number.channel == "evolution" and bool(number.evo_instance)}


@router.post("/numbers/{number_id}/send-list")
async def send_list(number_id: int, payload: SendListIn, session: AsyncSession = Depends(get_session)):
    """Manda a lista do kanban (orcamentos, follow-up...) pelo WhatsApp da linha.

    Vazio = para o numero da propria linha (cai no "Voce" do WhatsApp do cliente).
    So linha Evolution: na API oficial texto livre fora da janela de 24 h e recusado.
    """
    from app import phones
    from app.forms import line_phone

    number = await _require_number(session, number_id)
    if number.channel != "evolution" or not number.evo_instance:
        raise HTTPException(status_code=400, detail="Envio só por linha conectada pela Evolution. Use “Copiar” ou “Abrir no WhatsApp”.")
    digits = phones.digits(payload.to) or line_phone(number)
    if len(digits) < 10:
        raise HTTPException(status_code=400, detail="Informe o número com DDD (a linha ainda não tem número conhecido).")
    to = phones.to_wa_id(phones.to_e164(digits)) or digits
    try:
        await evolution.send_text(await _cfg(session, number), to, payload.text.strip())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"A linha não conseguiu enviar: {exc}") from exc
    return {"ok": True, "to": digits}


@router.get("/stages")
async def stages():
    """Etapas na ordem das colunas do kanban."""
    return [{"value": s, "label": STAGE_LABELS.get(s, s)} for s in CONTACT_STAGES]


class FunnelIn(BaseModel):
    preset: str
    labels: dict[str, str] | None = None
    hidden: list[str] | None = None


def _funnel_out(number: WaNumber) -> dict:
    return {
        **funnel_service.funnel_config(number.overrides),
        "presets": [{"id": k, **v} for k, v in funnel_service.PRESETS.items()],
    }


@router.get("/reports/commercial.html")
async def commercial_report(
    number_id: int | None = Query(default=None),
    start: date | None = Query(default=None, description="primeiro dia da semana (AAAA-MM-DD); padrão: últimos 7 dias"),
    funnel: str | None = Query(default=None, description="modelo de funil; padrão: o funil salvo da linha"),
    session: AsyncSession = Depends(get_session),
):
    """Relatório comercial da semana, pronto pro cliente (HTML, salva em PDF) — só leads de anúncio."""
    if number_id is not None:
        await _require_number(session, number_id)
        ids = [number_id]
    else:
        allowed = access.allowed()
        stmt = select(WaNumber.id).where(WaNumber.active.is_(True))
        if allowed is not None:
            stmt = stmt.where(WaNumber.id.in_(allowed or [-1]))
        ids = list((await session.execute(stmt)).scalars().all())
    if funnel is not None and funnel not in funnel_service.PRESETS:
        raise HTTPException(status_code=400, detail="Modelo de funil desconhecido.")
    first, last = reports.week_bounds(start)
    data = await reports.collect(session, ids, first, last)
    return Response(content=reports.build_html(data, funnel), media_type="text/html; charset=utf-8")


class CustomEventIn(BaseModel):
    name: str
    label: str = ""
    value: float | None = None


class CustomEventsIn(BaseModel):
    events: list[CustomEventIn]


@router.get("/numbers/{number_id}/custom-events")
async def get_custom_events(number_id: int, session: AsyncSession = Depends(get_session)):
    """Eventos personalizados da linha: aparecem no "Escolher evento" do CRM."""
    number = await _require_number(session, number_id)
    return {"events": rules_engine.line_custom_events(number.overrides)}


@router.put("/numbers/{number_id}/custom-events")
async def save_custom_events(number_id: int, payload: CustomEventsIn, session: AsyncSession = Depends(get_session)):
    number = await _require_number(session, number_id)
    try:
        cleaned = rules_engine.clean_custom_events([e.model_dump() for e in payload.events])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    number.overrides = {**(number.overrides or {}), "custom_events": cleaned}
    await session.commit()
    return {"events": cleaned}


class FollowupStepIn(BaseModel):
    delay: int
    unit: str = "days"
    text: str


class RetornoIn(BaseModel):
    enabled: bool = False
    keywords: list[str] = []
    direction: str = "customer"
    move_stage: bool = True
    steps: list[FollowupStepIn] = []


class SilenceIn(BaseModel):
    enabled: bool = False
    stages: list[str] = []
    move_stage: bool = True
    steps: list[FollowupStepIn] = []


class FollowupIn(BaseModel):
    window_start: str = "08:00"
    window_end: str = "20:00"
    weekdays_only: bool = False
    retorno: RetornoIn = RetornoIn()
    sem_resposta: SilenceIn = SilenceIn()


@router.get("/numbers/{number_id}/followup")
async def get_followup(number_id: int, session: AsyncSession = Depends(get_session)):
    """Follow-up da linha: retorno combinado e follow-up de quem parou de responder."""
    number = await _require_number(session, number_id)
    return {**followup_service.config(number.overrides), "channel": number.channel}


@router.put("/numbers/{number_id}/followup")
async def save_followup(number_id: int, payload: FollowupIn, session: AsyncSession = Depends(get_session)):
    number = await _require_number(session, number_id)
    try:
        cleaned = followup_service.clean_config(payload.model_dump(), followup_service.config(number.overrides))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    number.overrides = {**(number.overrides or {}), "followup": cleaned}
    await session.commit()
    return {**cleaned, "channel": number.channel}


async def _followup_out(session: AsyncSession, contact: Contact) -> dict:
    tasks = (
        await session.execute(
            select(FollowupTask).where(FollowupTask.contact_id == contact.id)
            .order_by(FollowupTask.id.desc()).limit(20)
        )
    ).scalars().all()
    tasks = sorted(tasks, key=lambda t: t.id)
    return {"active": any(t.status == "pending" for t in tasks), "stage": contact.stage,
            "tasks": [followup_service.serialize(t) for t in tasks]}


async def _followup_target(session: AsyncSession, contact_id: int) -> tuple[Contact, dict]:
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)
    number = await session.get(WaNumber, contact.wa_number_id) if contact.wa_number_id else None
    if number is None:
        raise HTTPException(status_code=400, detail="Conversa sem linha.")
    if contact.stage in ("fechado", "perdido"):
        raise HTTPException(status_code=400, detail="Lead fechado ou perdido não entra em follow-up.")
    return contact, followup_service.config(number.overrides)


@router.get("/contacts/{contact_id}/followup")
async def contact_followup(contact_id: int, session: AsyncSession = Depends(get_session)):
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)
    return await _followup_out(session, contact)


class FollowupStartIn(BaseModel):
    kind: str = "sem_resposta"


@router.post("/contacts/{contact_id}/followup")
async def start_contact_followup(
    contact_id: int, payload: FollowupStartIn | None = None, session: AsyncSession = Depends(get_session)
):
    """Inicia à mão a sequência configurada da linha (follow-up ou retorno) para este lead."""
    kind = (payload.kind if payload else None) or "sem_resposta"
    if kind not in followup_service.KINDS:
        raise HTTPException(status_code=400, detail="Tipo de follow-up inválido.")
    contact, cfg = await _followup_target(session, contact_id)
    if not cfg[kind]["steps"]:
        raise HTTPException(status_code=400, detail="Configure as mensagens da linha em Rastreamento.")
    await followup_service.start(session, contact, cfg, kind, "manual")
    await session.commit()
    return await _followup_out(session, contact)


class RetornoScheduleIn(BaseModel):
    due_at: datetime
    text: str


@router.post("/contacts/{contact_id}/followup/retorno")
async def schedule_contact_retorno(
    contact_id: int, payload: RetornoScheduleIn, session: AsyncSession = Depends(get_session)
):
    """Agenda o retorno combinado com o cliente: uma mensagem, na data e hora escolhidas."""
    contact, cfg = await _followup_target(session, contact_id)
    text = payload.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Escreva a mensagem do retorno.")
    due = payload.due_at if payload.due_at.tzinfo else payload.due_at.replace(tzinfo=followup_service.TZ)
    now = datetime.now(timezone.utc)
    if due < now - timedelta(minutes=5):
        raise HTTPException(status_code=400, detail="Escolha uma data e hora no futuro.")
    if due > now + timedelta(days=365):
        raise HTTPException(status_code=400, detail="No máximo 1 ano para frente.")
    await followup_service.schedule_retorno(session, contact, cfg, due, text[:1000], now)
    await session.commit()
    return await _followup_out(session, contact)


@router.delete("/contacts/{contact_id}/followup")
async def cancel_contact_followup(contact_id: int, session: AsyncSession = Depends(get_session)):
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)
    await followup_service.cancel(session, contact.id, "cancelado à mão")
    await session.commit()
    return await _followup_out(session, contact)


class CloseEventsIn(BaseModel):
    purchase: bool = True
    mql: bool = True
    mql_event: str = "QualifiedLead"
    mql_on_quote: bool = False


@router.get("/numbers/{number_id}/close-events")
async def get_close_events(number_id: int, session: AsyncSession = Depends(get_session)):
    """O que dispara sozinho quando o lead é movido à mão para o fechamento."""
    number = await _require_number(session, number_id)
    return close_events_config(number.overrides)


@router.put("/numbers/{number_id}/close-events")
async def save_close_events(number_id: int, payload: CloseEventsIn, session: AsyncSession = Depends(get_session)):
    number = await _require_number(session, number_id)
    name = payload.mql_event.strip()
    error = rules_engine.event_name_error(name)
    if error or name.startswith("__"):
        raise HTTPException(status_code=400, detail=f"Evento de MQL: {error or 'nome reservado.'}")
    number.overrides = {
        **(number.overrides or {}),
        "close_events": {
            "purchase": payload.purchase, "mql": payload.mql, "mql_event": name,
            "mql_on_quote": payload.mql_on_quote,
        },
    }
    await session.commit()
    return close_events_config(number.overrides)


@router.get("/numbers/{number_id}/funnel")
async def get_funnel(number_id: int, session: AsyncSession = Depends(get_session)):
    """Funil do kanban desta linha (nomes das etapas e quais ficam escondidas)."""
    return _funnel_out(await _require_number(session, number_id))


@router.put("/numbers/{number_id}/funnel")
async def save_funnel(number_id: int, payload: FunnelIn, session: AsyncSession = Depends(get_session)):
    number = await _require_number(session, number_id)
    try:
        cleaned = funnel_service.clean_funnel(payload.preset, payload.labels, payload.hidden)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    number.overrides = {**(number.overrides or {}), "crm_funnel": cleaned}
    await session.commit()
    return _funnel_out(number)


@router.get("/contacts")
async def list_contacts(
    number_id: int | None = Query(default=None),
    stage: str | None = Query(default=None),
    q: str | None = Query(default=None, description="nome, telefone, nota ou texto da conversa"),
    only_attributed: bool = Query(default=False),
    order: str = Query(default="last_message", description="last_message | created | name"),
    limit: int = Query(default=300, le=1000),
    session: AsyncSession = Depends(get_session),
):
    counts = dict(
        (
            await session.execute(
                select(Conversion.contact_id, func.count()).group_by(Conversion.contact_id)
            )
        ).all()
    )

    stmt = access.scope(select(Contact).limit(limit), Contact.wa_number_id, number_id)
    if stage:
        if stage not in CONTACT_STAGES:
            raise HTTPException(status_code=400, detail=f"Etapa inválida: {stage}")
        stmt = stmt.where(Contact.stage == stage)
    if only_attributed:
        stmt = stmt.where(
            Contact.ctwa_clid.is_not(None)
            | Contact.gclid.is_not(None)
            | Contact.wbraid.is_not(None)
            | Contact.gbraid.is_not(None)
        )
    if q:
        like = f"%{q.strip()}%"
        # a busca entra na conversa inteira, nao so no resumo da ultima mensagem:
        # procurar "orcamento" e nao achar quem falou disso ontem seria inutil.
        in_messages = select(Message.contact_id).where(Message.body.ilike(like))
        stmt = stmt.where(
            or_(
                Contact.name.ilike(like),
                Contact.wa_id.ilike(like),
                Contact.phone_e164.ilike(like),
                Contact.last_message_body.ilike(like),
                Contact.note.ilike(like),
                Contact.id.in_(in_messages),
            )
        )

    if order == "name":
        stmt = stmt.order_by(Contact.name.is_(None), Contact.name)
    elif order == "created":
        stmt = stmt.order_by(desc(Contact.created_at))
    else:
        # conversa sem ultima mensagem (veio da agenda, nunca falou) vai pro fim
        stmt = stmt.order_by(
            Contact.last_message_at.is_(None), desc(Contact.last_message_at), desc(Contact.id)
        )

    rows = (await session.execute(stmt)).scalars().all()
    return await _serialize_many(session, rows, counts)


@router.get("/campaigns")
async def campaigns(
    number_id: int | None = Query(default=None), session: AsyncSession = Depends(get_session)
):
    """Leads agrupados por origem/campanha — o filtro e o resumo do topo do CRM."""
    stmt = access.scope(select(Contact), Contact.wa_number_id, number_id)
    rows = (await session.execute(stmt)).scalars().all()

    conv_stmt = select(Conversion.contact_id, func.count()).group_by(Conversion.contact_id)
    counts = dict((await session.execute(conv_stmt)).all())

    groups: dict[str, dict] = {}
    for item in await _serialize_many(session, rows, counts):
        src = item["source"]
        g = groups.setdefault(
            src["key"],
            {
                "key": src["key"],
                "channel": src["channel"],
                "channel_label": src["channel_label"],
                "platform": src["platform"],
                "campaign_name": src["campaign_name"],
                "campaign_id": src["campaign_id"],
                "objective": src["objective"],
                "objective_label": src["objective_label"],
                "suggested_event": src["suggested_event"],
                "ad_ids": [],
                "contacts": 0,
                "won": 0,
                "with_conversion": 0,
            },
        )
        g["contacts"] += 1
        g["won"] += 1 if item["stage"] == "fechado" else 0
        g["with_conversion"] += 1 if item["conversions"] else 0
        if src["ad_id"] and src["ad_id"] not in g["ad_ids"]:
            g["ad_ids"].append(src["ad_id"])

    cfg = await _CfgCache(session).get(number_id)
    return {
        "has_ads_token": bool(meta_ads.ads_token(cfg)),
        "groups": sorted(groups.values(), key=lambda g: (-g["contacts"], g["key"])),
        "objectives": [
            {
                "value": o,
                "label": meta_ads.objective_label(o),
                "event": meta_ads.event_for_objective(o, cfg),
                "default_event": meta_ads.OBJECTIVE_EVENTS.get(o),
            }
            for o in meta_ads.EDITABLE_OBJECTIVES
        ],
    }


@router.post("/campaigns/resolve")
async def resolve_campaigns(
    number_id: int | None = Query(default=None),
    force: bool = Query(default=False, description="consulta de novo até o que já foi resolvido"),
    session: AsyncSession = Depends(get_session),
):
    """Consulta na Marketing API a campanha dos anúncios dos leads dessa linha."""
    ids = access.number_ids_or_all(number_id)
    if ids is None:
        cfg = await _CfgCache(session).get(number_id)
        return await campaigns_service.resolve_for_number(session, cfg, number_id, force=force)
    # usuario de operacao: consulta linha por linha das dele
    total: dict = {"ads": 0, "checked": 0, "resolved": 0, "errors": [], "has_token": False}
    for nid in ids:
        out = await campaigns_service.resolve_for_number(session, await _CfgCache(session).get(nid), nid, force=force)
        for k in ("ads", "checked", "resolved"):
            total[k] += out.get(k, 0)
        total["errors"] += out.get("errors", [])
        total["has_token"] = total["has_token"] or out.get("has_token", False)
    return total


class CampaignIn(BaseModel):
    campaign_name: str | None = None
    adset_name: str | None = None
    ad_name: str | None = None
    objective: str | None = None


@router.put("/campaigns/{ad_id}")
async def set_campaign(ad_id: str, payload: CampaignIn, session: AsyncSession = Depends(get_session)):
    """Campanha preenchida à mão — para quem não tem token com `ads_read`.

    Fica marcada como manual e a consulta automática nunca a sobrescreve.
    Mandar tudo vazio desfaz o manual e devolve o anúncio para a consulta.
    """
    if access.is_restricted():
        # so mexe em anuncio que trouxe lead pra uma linha dele
        owned = await session.execute(
            access.scope(select(Contact.id).where(Contact.source_id == ad_id).limit(1), Contact.wa_number_id)
        )
        if owned.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Anúncio não encontrado nas suas linhas.")
    row = await session.get(AdCampaign, ad_id)
    fields = payload.model_dump()
    if not any((v or "").strip() for v in fields.values()):
        if row is not None:
            await session.delete(row)
            await session.commit()
        return {"ad_id": ad_id, "removed": True}

    if payload.objective and payload.objective not in meta_ads.OBJECTIVE_LABEL:
        raise HTTPException(status_code=400, detail=f"Objetivo desconhecido: {payload.objective}")
    if row is None:
        row = AdCampaign(ad_id=ad_id)
        session.add(row)
    for key, value in fields.items():
        setattr(row, key, (value or "").strip() or None)
    row.manual = True
    row.status = "manual"
    row.error = None
    await session.commit()
    await session.refresh(row)
    return campaigns_service.serialize_campaign(row)


@router.get("/pipeline")
async def pipeline(
    number_id: int | None = Query(default=None), session: AsyncSession = Depends(get_session)
):
    """Contagem por etapa + os totais que o cabeçalho do CRM mostra."""

    def scoped(stmt):
        return access.scope(stmt, Contact.wa_number_id, number_id)

    by_stage = dict(
        (await session.execute(scoped(select(Contact.stage, func.count()).group_by(Contact.stage)))).all()
    )
    total = (await session.execute(scoped(select(func.count(Contact.id))))).scalar_one()
    attributed = (
        await session.execute(
            scoped(select(func.count(Contact.id)).where(Contact.ctwa_clid.is_not(None)))
        )
    ).scalar_one()
    unread = (
        await session.execute(
            scoped(select(func.count(Contact.id)).where(Contact.unread_count > 0))
        )
    ).scalar_one()
    synced = (
        await session.execute(scoped(select(func.count(Contact.id)).where(Contact.origin == "sync")))
    ).scalar_one()

    return {
        "stages": {s: by_stage.get(s, 0) for s in CONTACT_STAGES},
        "total": total,
        "attributed": attributed,
        "unread": unread,
        "from_sync": synced,
    }


@router.get("/activity")
async def activity(
    number_id: int | None = Query(default=None), session: AsyncSession = Depends(get_session)
):
    """Cursor barato de mudanca — e o que faz a tela do CRM se atualizar sozinha.

    A tela pergunta por isto de poucos em poucos segundos. Enquanto o `cursor`
    for o mesmo, nada mudou e nada e recarregado; quando muda (mensagem nova,
    conversa nova, etapa movida, lida/nao lida, conversao disparada) a tela
    refaz as consultas pesadas. Sao cinco agregacoes em coluna indexada: barato
    o bastante pra rodar a cada poucos segundos com a tela aberta o dia todo.
    """

    def scoped(stmt):
        return access.scope(stmt, Contact.wa_number_id, number_id)

    contacts = (await session.execute(scoped(select(func.count(Contact.id))))).scalar_one()
    # `last_seen_at` tem onupdate: qualquer mexida na conversa (etapa, nota,
    # marcar como lida, mensagem nova) empurra esse relogio pra frente.
    touched = (await session.execute(scoped(select(func.max(Contact.last_seen_at))))).scalar_one()
    unread = (
        await session.execute(scoped(select(func.coalesce(func.sum(Contact.unread_count), 0))))
    ).scalar_one()

    msg_stmt = select(func.count(Message.id), func.max(Message.id))
    if number_id is not None or access.is_restricted():
        msg_stmt = access.scope(
            msg_stmt.join(Contact, Message.contact_id == Contact.id), Contact.wa_number_id, number_id
        )
    messages, last_message_id = (await session.execute(msg_stmt)).one()

    conv_stmt = select(func.count(Conversion.id))
    if number_id is not None or access.is_restricted():
        conv_stmt = access.scope(
            conv_stmt.join(Contact, Conversion.contact_id == Contact.id), Contact.wa_number_id, number_id
        )
    conversions = (await session.execute(conv_stmt)).scalar_one()

    # o SQLite devolve datas agregadas ora como datetime, ora como texto — pro
    # cursor tanto faz, desde que seja sempre a mesma forma pra mesma data
    stamp = touched.isoformat() if hasattr(touched, "isoformat") else str(touched or "-")

    return {
        "contacts": contacts,
        "messages": messages,
        "last_message_id": last_message_id or 0,
        "unread": int(unread or 0),
        "conversions": conversions,
        "last_activity_at": touched,
        # a tela compara so isto: mudou a string, recarrega
        "cursor": (
            f"{contacts}:{messages}:{last_message_id or 0}:{int(unread or 0)}:{conversions}:{stamp}"
        ),
    }


@router.get("/contacts/{contact_id}")
async def get_contact(
    contact_id: int,
    session: AsyncSession = Depends(get_session),
    focus: int | None = Query(default=None, description="mensagem que a busca quer mostrar"),
):
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)

    msgs = (
        (
            await session.execute(
                select(Message)
                .where(Message.contact_id == contact_id)
                .order_by(Message.sent_at)
                .limit(300)
            )
        )
        .scalars()
        .all()
    )
    if isinstance(focus, int) and all(m.id != focus for m in msgs):
        # resultado da busca fora da janela carregada: a conversa abre em volta dele
        target = await session.get(Message, focus)
        if target is not None and target.contact_id == contact_id:
            before = (
                await session.execute(
                    select(Message).where(Message.contact_id == contact_id, Message.sent_at < target.sent_at)
                    .order_by(desc(Message.sent_at)).limit(150)
                )
            ).scalars().all()
            after = (
                await session.execute(
                    select(Message).where(Message.contact_id == contact_id, Message.sent_at >= target.sent_at)
                    .order_by(Message.sent_at).limit(150)
                )
            ).scalars().all()
            msgs = [*reversed(before), *after]

    app_before = contact.ad_source_app
    if not contact.ctwa_clid or (contact.source_id and not contact.ad_source_app):
        # Confere o payload de cada mensagem gravada. O `externalAdReply` pode ter
        # entrado por um caminho que nao olhava o anuncio (sync antigo, historico
        # puxado antes da correcao); se esta no `raw` que a tela mostra, o lead
        # tem que sair daqui atribuido — nao na proxima rodada do sync.
        found = [apply_ad_attribution(contact, m.raw or {}) for m in msgs]
        if any(found):
            log.info("contato %s: ctwa_clid achado no payload de uma mensagem gravada", contact.id)
        if any(found) or contact.ad_source_app != app_before:
            await session.commit()
            await session.refresh(contact)

    cfg = await _CfgCache(session).get(contact.wa_number_id)
    # abrir a conversa e a hora de saber a campanha: consulta aqui mesmo se faltar
    campaign = (
        await campaigns_service.resolve_ad(session, cfg, contact.source_id) if contact.source_id else None
    )

    convs = (
        (
            await session.execute(
                select(Conversion)
                .options(selectinload(Conversion.dispatches))
                .where(Conversion.contact_id == contact_id)
                .order_by(desc(Conversion.created_at))
            )
        )
        .scalars()
        .all()
    )

    from app.routers.conversions import serialize_conversion

    return {
        **serialize(contact, len(convs), campaign, cfg,
                    next_followup=(await followup_service.next_pending(session, [contact.id])).get(contact.id)),
        "messages": [
            {
                "id": m.id,
                "direction": m.direction,
                "type": m.msg_type,
                "body": m.body,
                "sent_at": m.sent_at,
                "wamid": m.wamid,
                # o payload cru NAO vem aqui: uma conversa com anexo carrega
                # miniatura em base64, e 300 mensagens dessas travariam a tela.
                # Quem quiser ver pede a mensagem especifica em /messages/{id}/payload.
                "has_payload": bool(m.raw) or m.webhook_log_id is not None,
                # foto/audio/video: o envelope (tipo, duracao, miniatura); o arquivo
                # vem sob demanda em /messages/{id}/media
                "media": media_service.info(m.msg_type, m.raw or {}),
            }
            for m in msgs
        ],
        "conversion_events": [serialize_conversion(c) for c in convs],
    }


@router.get("/messages/{message_id}/payload")
async def message_payload(message_id: int, session: AsyncSession = Depends(get_session)):
    """Tudo que chegou nessa mensagem: o objeto cru + o POST inteiro do webhook.

    Duas camadas, porque sao coisas diferentes e as duas fazem falta na hora de
    entender por que um lead nao foi atribuido:

    * `raw` — o objeto da mensagem como o WhatsApp mandou (`key`, `message`,
      `contextInfo.externalAdReply`, `messageTimestamp`);
    * `webhook` — o POST inteiro em que ela veio: envelope (`event`, `instance`,
      `date_time`), o lote todo e o resumo do que o sistema fez com ele.

    Mensagem trazida pelo "puxar historico" nao tem webhook: ela foi buscada na
    Evolution, nao entregue por ela. Nesse caso `webhook` vem nulo e so `raw` existe.
    """
    message = await session.get(Message, message_id)
    if message is None or not access.can_see(
        (await session.get(Contact, message.contact_id)).wa_number_id if message.contact_id else None
    ):
        raise HTTPException(status_code=404, detail="Mensagem não encontrada.")

    log_row = (
        await session.get(WebhookLog, message.webhook_log_id)
        if message.webhook_log_id is not None
        else None
    )

    return {
        "id": message.id,
        "contact_id": message.contact_id,
        "wamid": message.wamid,
        "direction": message.direction,
        "type": message.msg_type,
        "body": message.body,
        "sent_at": message.sent_at,
        "raw": message.raw or {},
        # o que o sistema le do anuncio nesse payload — e o que decide a atribuicao.
        # `ignored_from_me`: bloco de anuncio em mensagem enviada pela propria linha
        # nao conta (e o aparelho clicando no anuncio de outra empresa).
        "ad": ad_referral(message.raw or {}),
        "ad_ignored_from_me": bool(message.raw) and is_from_me(message.raw),
        "webhook": None
        if log_row is None
        else {
            "id": log_row.id,
            "summary": log_row.summary,
            "created_at": log_row.created_at,
            "instance": log_row.phone_number_id,
            "wa_number_id": log_row.wa_number_id,
            "payload": log_row.payload,
        },
    }


@router.get("/messages/{message_id}/media")
async def message_media(message_id: int, session: AsyncSession = Depends(get_session)):
    """O arquivo da foto, audio, video ou documento dessa mensagem."""
    message = await session.get(Message, message_id)
    contact = await session.get(Contact, message.contact_id) if message is not None else None
    if message is None or contact is None or not access.can_see(contact.wa_number_id):
        raise HTTPException(status_code=404, detail="Mensagem não encontrada.")
    number = await session.get(WaNumber, contact.wa_number_id) if contact.wa_number_id else None
    if number is None:
        raise HTTPException(status_code=400, detail="Conversa sem linha: não sei onde buscar o arquivo.")
    try:
        data, mime = await media_service.fetch(
            message.id, number.channel or "evolution", await _cfg(session, number), message.msg_type, message.raw or {}
        )
    except media_service.MediaError as exc:
        raise HTTPException(status_code=422, detail=f"Não consegui abrir o arquivo: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        log.warning("midia da mensagem %s falhou: %s", message_id, exc)
        raise HTTPException(status_code=502, detail="Não consegui buscar o arquivo agora — tente de novo.") from exc
    mime, inline = media_service.safe_mime(mime)
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            # aberto direto no navegador, nada desse arquivo roda como pagina
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Content-Disposition": "inline" if inline else "attachment",
        },
    )


@router.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=200),
    number_id: int | None = Query(default=None, description="vazio = todas as linhas do usuário"),
    session: AsyncSession = Depends(get_session),
):
    """Busca como a do WhatsApp Web: conversas e mensagens com o texto, em todas as campanhas."""
    found = await crm_search.keyword(session, q, number_id)
    contacts = await _serialize_many(session, found["contacts"])
    others = await _serialize_many(session, found.get("message_contacts") or [])
    return {"q": found["q"], "contacts": contacts, "messages": found["messages"],
            "message_contacts": others}


class AiSearchIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    number_id: int | None = None


@router.post("/search/ai")
async def search_ai(payload: AiSearchIn, session: AsyncSession = Depends(get_session)):
    """Pergunta em linguagem natural sobre as conversas; a IA aponta quais respondem."""
    try:
        found = await crm_search.ai(session, payload.question, payload.number_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    serialized = await _serialize_many(session, [r["contact"] for r in found["results"]])
    return {
        **{k: found[k] for k in ("answer", "terms", "source", "ai_error")},
        "results": [
            {"contact": c, "reason": r["reason"], "messages": r["messages"]}
            for c, r in zip(serialized, found["results"])
        ],
    }


class ContactPatch(BaseModel):
    stage: str | None = None
    # valor do fechamento (receita do funil); so vale com a etapa "fechado"
    deal_value: float | None = None
    # valor do orcamento/proposta enviado; vale em qualquer etapa
    quote_value: float | None = None
    # data da venda (opcional, recomendada): so vale com a etapa "fechado"
    closed_on: date | None = None
    note: str | None = None
    name: str | None = None
    mark_read: bool = False


@router.patch("/contacts/{contact_id}")
async def patch_contact(
    contact_id: int, payload: ContactPatch, session: AsyncSession = Depends(get_session)
):
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)

    closed_now = quoted_now = False
    if payload.stage is not None:
        if payload.stage not in CONTACT_STAGES:
            raise HTTPException(status_code=400, detail=f"Etapa inválida: {payload.stage}")
        if payload.stage != contact.stage:
            closed_now = payload.stage == "fechado"
            quoted_now = payload.stage == "agendado"
            funnel_service.set_manual(contact, payload.stage, payload.deal_value)
    if payload.deal_value is not None and (payload.stage or contact.stage) == "fechado":
        contact.deal_value = payload.deal_value
    if payload.closed_on is not None and (payload.stage or contact.stage) == "fechado":
        if payload.closed_on > datetime.now(attendance_tz).date():
            raise HTTPException(status_code=400, detail="A data da venda não pode ser no futuro.")
        # meio-dia no fuso da plataforma: a data nao "escorrega" pro dia anterior em UTC
        contact.closed_at = datetime.combine(payload.closed_on, dtime(12, 0), attendance_tz).astimezone(timezone.utc)
    if payload.quote_value is not None:
        if payload.quote_value < 0:
            raise HTTPException(status_code=400, detail="Valor do orçamento não pode ser negativo.")
        contact.quote_value = payload.quote_value or None
    if payload.note is not None:
        contact.note = payload.note or None
    if payload.name is not None:
        contact.name = payload.name.strip() or None
    if payload.mark_read:
        contact.unread_count = 0

    await session.commit()

    # moveu a mao para o fechamento (Purchase + MQL) ou para o orcamento (MQL, se ligado)
    auto_events: list[dict] = []
    if (closed_now or quoted_now) and contact.wa_number_id is not None:
        number = await session.get(WaNumber, contact.wa_number_id)
        try:
            cfg = await _cfg(session, number)
            if closed_now:
                fired = await fire_on_close(session, cfg, contact, number.overrides, contact.deal_value)
            else:
                fired = await fire_on_quote(session, cfg, contact, number.overrides)
            for conv in fired:
                await session.refresh(conv, ["dispatches"])
                auto_events.append({
                    "event_name": conv.event_name,
                    "value": conv.value,
                    "ok": bool(conv.dispatches) and all(d.status == "ok" for d in conv.dispatches),
                })
        except Exception:  # noqa: BLE001 — o movimento no funil vale mesmo se o envio falhar
            log.exception("contato %s: disparo automatico do funil falhou", contact.id)
            auto_events.append({"event_name": "erro", "value": None, "ok": False})

    await session.refresh(contact)
    out = (await _serialize_many(session, [contact]))[0]
    out["auto_events"] = auto_events
    return out


@router.post("/sync")
async def sync(
    number_id: int = Query(..., description="linha cujo WhatsApp será lido"),
    session: AsyncSession = Depends(get_session),
):
    """Puxa contatos e conversas da instância para o CRM dessa linha."""
    number = await _require_number(session, number_id)
    if number.channel != "evolution":
        raise HTTPException(
            status_code=400, detail="Só linha na Evolution API expõe a agenda e as conversas."
        )
    try:
        result = await crm_service.sync_from_instance(session, number, await _cfg(session, number))
    except evolution.EvolutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"number_id": number.id, **result}


@router.post("/contacts/{contact_id}/messages/sync")
async def sync_messages(
    contact_id: int,
    limit: int = Query(default=60, le=200),
    session: AsyncSession = Depends(get_session),
):
    """Histórico dessa conversa, buscado na Evolution. Não dispara regra nenhuma."""
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)
    if contact.wa_number_id is None:
        raise HTTPException(status_code=400, detail="Conversa sem linha: não sei em qual instância buscar.")

    number = await _require_number(session, contact.wa_number_id)
    try:
        result = await crm_service.sync_messages(
            session, number, await _cfg(session, number), contact, limit=limit
        )
    except evolution.EvolutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


class ReplyIn(BaseModel):
    text: str = Field(min_length=1)


@router.post("/contacts/{contact_id}/reply")
async def reply(contact_id: int, payload: ReplyIn, session: AsyncSession = Depends(get_session)):
    """Responde pela Evolution, direto da caixa de entrada.

    A mensagem NAO e gravada aqui: a Evolution devolve o evento `SEND_MESSAGE` no
    webhook, e e por lá que ela entra — junto com a avaliacao das regras de
    palavra-chave. Gravar dos dois lados duplicaria a conversa e o disparo.
    """
    contact = await session.get(Contact, contact_id)
    access.ensure_contact(contact)
    if contact.wa_number_id is None:
        raise HTTPException(status_code=400, detail="Conversa sem linha: não sei por qual número enviar.")

    number = await _require_number(session, contact.wa_number_id)
    if number.channel != "evolution":
        raise HTTPException(status_code=400, detail="Resposta pelo CRM só em linha na Evolution API.")

    # Conversa que so se identifica por LID: o destino tem de ser o jid do LID.
    # O `wa_id` dela nao e telefone, e a Evolution nao teria pra quem mandar.
    to = f"{contact.wa_lid}@lid" if contact.wa_lid and contact.wa_id == contact.wa_lid else contact.wa_id

    try:
        body = await evolution.send_text(await _cfg(session, number), to, payload.text)
    except evolution.EvolutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"sent": True, "response": body}
