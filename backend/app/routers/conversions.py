"""Disparo e historico dos eventos de conversao.

Multi-numero: o destino de uma conversao sai da linha do contato. Se o numero
tiver pixel/dataset ou conta do Google proprios, o evento vai pra la; se nao
tiver, cai nos destinos globais. Quem resolve isso e `_cfg_for_contact`.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import numbers as numbers_service
from app import settings_store
from app import access
from app.db import get_session
from app.firing import fire_event
from app.models import Contact, Conversion, WaNumber
from app.services.dispatch import ALL_DESTINATIONS, dispatch_conversion, enabled_destinations
from app.services.meta_ads import OBJECTIVE_EVENT

router = APIRouter(prefix="/api", tags=["conversions"])


def serialize_dispatch(d) -> dict:
    return {
        "id": d.id,
        "destination": d.destination,
        "status": d.status,
        "http_status": d.http_status,
        "error": d.error,
        "request_payload": d.request_payload,
        "response_body": d.response_body,
        "created_at": d.created_at,
    }


def serialize_conversion(c: Conversion, contact: Contact | None = None) -> dict:
    out = {
        "id": c.id,
        "contact_id": c.contact_id,
        "event_name": c.event_name,
        "event_id": c.event_id,
        "value": c.value,
        "currency": c.currency,
        "note": c.note,
        "is_test": c.is_test,
        "source": c.source,
        "rule_id": c.rule_id,
        "created_at": c.created_at,
        "dispatches": [serialize_dispatch(d) for d in (c.dispatches or [])],
    }
    if contact is not None:
        out["contact"] = {"id": contact.id, "wa_id": contact.wa_id, "name": contact.name}
        out["wa_number_id"] = contact.wa_number_id
    return out


class ConversionIn(BaseModel):
    contact_id: int
    event_name: str | None = None
    value: float | None = None
    currency: str | None = None
    note: str | None = None
    is_test: bool = True
    destinations: list[str] = Field(default_factory=list)


async def _cfg_for_contact(session: AsyncSession, contact: Contact) -> dict:
    """Config efetiva da linha do contato (com fallback no global)."""
    global_cfg = await settings_store.load(session)
    number = (
        await session.get(WaNumber, contact.wa_number_id) if contact.wa_number_id is not None else None
    )
    return numbers_service.effective_cfg(global_cfg, number)


@router.get("/conversions")
async def list_conversions(
    number_id: int | None = Query(default=None),
    limit: int = Query(default=100, le=500),
    session: AsyncSession = Depends(get_session),
):
    stmt = (
        select(Conversion)
        .options(selectinload(Conversion.dispatches), selectinload(Conversion.contact))
        .order_by(desc(Conversion.id))
        .limit(limit)
    )
    if number_id is not None or access.is_restricted():
        stmt = access.scope(
            stmt.join(Contact, Contact.id == Conversion.contact_id), Contact.wa_number_id, number_id
        )
    rows = (await session.execute(stmt)).scalars().all()
    return [serialize_conversion(c, c.contact) for c in rows]


@router.post("/conversions")
async def create_conversion(payload: ConversionIn, session: AsyncSession = Depends(get_session)):
    contact = await session.get(Contact, payload.contact_id)
    access.ensure_contact(contact)

    cfg = await _cfg_for_contact(session, contact)
    invalid = [d for d in payload.destinations if d not in ALL_DESTINATIONS]
    if invalid:
        raise HTTPException(status_code=400, detail=f"Destino invalido: {', '.join(invalid)}")

    if payload.event_name:
        from app.services.rules import event_name_error

        payload.event_name = payload.event_name.strip()
        if error := event_name_error(payload.event_name):
            raise HTTPException(status_code=400, detail=error)

    targets = payload.destinations or enabled_destinations(cfg)
    if not targets:
        raise HTTPException(
            status_code=400,
            detail="Nenhum destino habilitado para essa linha. Ative um em Destinos (global) ou "
            "nos destinos do próprio número — ou escolha na hora do disparo.",
        )

    conv = await fire_event(
        session,
        cfg,
        contact,
        event_name=payload.event_name or cfg.get("default_event_name") or "Lead",
        value=payload.value,
        currency=payload.currency,
        is_test=payload.is_test,
        note=payload.note,
        source="manual",
        destinations=targets,
    )

    refreshed = (
        await session.execute(
            select(Conversion).options(selectinload(Conversion.dispatches)).where(Conversion.id == conv.id)
        )
    ).scalar_one()
    return serialize_conversion(refreshed, contact)


@router.post("/conversions/{conversion_id}/retry")
async def retry_conversion(
    conversion_id: int,
    destinations: list[str] | None = None,
    force: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
):
    """Reenvia a MESMA conversao (mesmo event_id) — o Meta deduplica pelo event_id.

    Com `destinations` explicito, manda so esses (sem puxar o formato paralelo).
    `force` pula as checagens locais pra ver a resposta real do destino.
    """
    conv = (
        await session.execute(
            select(Conversion).options(selectinload(Conversion.dispatches)).where(Conversion.id == conversion_id)
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversao nao encontrada.")

    contact = await session.get(Contact, conv.contact_id)
    access.ensure_contact(contact)

    cfg = await _cfg_for_contact(session, contact)
    targets = destinations or [d.destination for d in conv.dispatches if d.status == "error"] or None
    await dispatch_conversion(session, cfg, conv, contact, targets, force=force, exact=bool(destinations))

    refreshed = (
        await session.execute(
            select(Conversion).options(selectinload(Conversion.dispatches)).where(Conversion.id == conv.id)
        )
    ).scalar_one()
    return serialize_conversion(refreshed, contact)


@router.post("/conversions/preview")
async def preview_conversion(payload: ConversionIn, session: AsyncSession = Depends(get_session)):
    """Monta os payloads sem enviar nada — pra conferir o que sairia."""
    contact = await session.get(Contact, payload.contact_id)
    access.ensure_contact(contact)

    cfg = await _cfg_for_contact(session, contact)
    from datetime import datetime, timezone

    from app.services import google_ads, meta_capi
    from app.tracking import to_e164

    event_name = payload.event_name or cfg.get("default_event_name") or "Lead"
    if event_name == OBJECTIVE_EVENT:
        from app.campaigns import event_for_contact

        event_name, _ = await event_for_contact(session, cfg, contact)
    currency = payload.currency or cfg.get("default_currency") or "BRL"
    event_id = "preview-nao-enviado"
    previews: dict = {}

    try:
        previews["meta_capi"] = meta_capi.build_payload(
            event_name=event_name,
            event_id=event_id,
            ctwa_clid=contact.ctwa_clid,
            phone=contact.phone_e164 or to_e164(contact.wa_id),
            **meta_capi.business_ids(cfg),
            value=payload.value,
            currency=currency,
            test_event_code=(cfg.get("meta_test_event_code") or None) if payload.is_test else None,
        )
    except Exception as exc:  # noqa: BLE001
        previews["meta_capi"] = {"error": str(exc)}

    page_id = meta_capi.page_id_for(cfg, contact.ad_source_app)
    if page_id:
        from app.models import AdCampaign
        from app.services.dispatch import ad_custom_data

        campaign = await session.get(AdCampaign, contact.source_id) if contact.source_id else None
        previews["meta_capi_page"] = meta_capi.build_page_payload(
            event_name=event_name,
            event_id=event_id,
            ctwa_clid=contact.ctwa_clid,
            phone=contact.phone_e164 or to_e164(contact.wa_id),
            page_id=page_id,
            value=payload.value,
            currency=currency,
            test_event_code=(cfg.get("meta_test_event_code") or None) if payload.is_test else None,
            ad=ad_custom_data(contact, campaign),
        )

    try:
        previews["google_ads"] = google_ads.build_payload(
            cfg,
            gclid=contact.gclid,
            wbraid=contact.wbraid,
            gbraid=contact.gbraid,
            value=payload.value,
            currency=currency,
            when=datetime.now(timezone.utc),
        )
    except Exception as exc:  # noqa: BLE001
        previews["google_ads"] = {"error": str(exc)}

    previews["webhook"] = {
        "event_name": event_name,
        "contact": {"wa_id": contact.wa_id, "name": contact.name},
        "attribution": {"ctwa_clid": contact.ctwa_clid, "gclid": contact.gclid, "ad_id": contact.source_id},
    }
    return previews
