"""Pontos de contato do lead: cada visita ao site e cada anuncio, com data.

O lead e o mesmo numero de WhatsApp dentro da linha. Quando essa pessoa passa
pelo site (TL_ID ligado a conversa) e, antes ou depois, chega por um anuncio de
clique para WhatsApp, os dois caminhos caem no mesmo `Contact` — mas o contato
guarda so a primeira atribuicao de cada tipo. Esta camada registra a sequencia:

    Google Ads (site, 03/12) -> Anuncio Meta (10/12) -> WhatsApp -> Agendou -> Fechou

E so leitura para a tela. Conversao nenhuma usa isso: o que vai pro Meta e pro
Google continua vindo do `Contact` (ctwa_clid, gclid, utm), que aqui nao muda.
"""

import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Contact, ContactTouch

log = logging.getLogger(__name__)

APP_LABELS = {"instagram": "Instagram", "facebook": "Facebook", "whatsapp": "WhatsApp", "messenger": "Messenger"}

# marcos do funil que entram na linha do tempo depois da chegada no WhatsApp
MILESTONES = (
    ("mql_at", "mql"),
    ("conversation_at", "conversando"),
    ("scheduled_at", "agendado"),
    ("attended_at", "compareceu"),
    ("closed_at", "fechado"),
    ("lost_at", "perdido"),
)


def _aware(stamp: datetime | None) -> datetime | None:
    if stamp is None:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def parse_at(iso: str | None) -> datetime:
    return _aware(datetime.fromisoformat(iso)) if iso else _EPOCH


def _iso(stamp: datetime | None) -> str | None:
    stamp = _aware(stamp)
    return stamp.isoformat() if stamp else None


async def _ensure_id(session: AsyncSession, contact: Contact) -> None:
    if contact.id is None:
        await session.flush()


async def _exists(session: AsyncSession, contact_id: int, key: str) -> bool:
    found = await session.execute(
        select(ContactTouch.id).where(ContactTouch.contact_id == contact_id, ContactTouch.key == key).limit(1)
    )
    return found.scalar() is not None


def _app_from_url(url: str | None) -> str | None:
    """A Cloud API nao diz o app do anuncio; o link do anuncio costuma dizer."""
    host = (urlparse(url or "").hostname or "").lower()
    if "instagram" in host:
        return "instagram"
    if "facebook" in host or host in ("fb.me", "fb.com", "m.me"):
        return "facebook"
    return None


def ad_label(source_app: str | None, source_type: str | None, source_url: str | None = None) -> str:
    app = APP_LABELS.get((source_app or _app_from_url(source_url) or "").lower())
    base = "Post impulsionado" if (source_type or "").lower() == "post" else "Anúncio"
    return f"{base} {app}" if app else f"{base} Meta"


def site_fields(summary: dict) -> dict:
    """Canal, rotulo, data e detalhe de uma visita ao site, a partir do resumo da jornada."""
    origin = summary.get("origin") or {}
    first = summary.get("first_touch") or {}
    last = summary.get("last_touch") or {}
    clicked = summary.get("clicked_whatsapp_at")
    return {
        "channel": origin.get("channel") or "site",
        "label": f"Site · {origin['label']}" if origin.get("label") else "Site",
        "at": _aware(summary.get("started_at")),
        "detail": {
            "transaction_id": summary.get("transaction_id"),
            "landing_page": summary.get("landing_page"),
            "campaign": last.get("campaign") or first.get("campaign"),
            "pages": len(summary.get("pages") or []),
            "clicked_whatsapp_at": _iso(clicked) if isinstance(clicked, datetime) else clicked,
            "first_origin": (summary.get("first_origin") or {}).get("label"),
        },
    }


async def record_site(session: AsyncSession, contact: Contact, summary: dict, at: datetime | None = None) -> None:
    """Registra a visita ao site (uma vez por TL_ID) que foi ligada a este lead."""
    tl = summary.get("transaction_id")
    if not tl:
        return
    await _ensure_id(session, contact)
    key = f"site:{tl}"
    if await _exists(session, contact.id, key):
        return
    fields = site_fields(summary)
    session.add(
        ContactTouch(
            contact_id=contact.id,
            wa_number_id=contact.wa_number_id,
            kind="site",
            key=key,
            at=fields["at"] or _aware(at) or datetime.now(timezone.utc),
            channel=fields["channel"],
            label=fields["label"],
            detail=fields["detail"],
        )
    )


async def forget_site(session: AsyncSession, contact: Contact, tl: str | None) -> None:
    """A jornada foi desligada do lead: a visita sai da linha do tempo."""
    if tl and contact.id is not None:
        await session.execute(
            delete(ContactTouch).where(ContactTouch.contact_id == contact.id, ContactTouch.key == f"site:{tl}")
        )


async def record_ad(session: AsyncSession, contact: Contact, attribution: dict, at: datetime | None) -> None:
    """Registra a chegada por anuncio (uma vez por ctwa_clid) — inclusive de quem ja era lead."""
    clid = attribution.get("ctwa_clid")
    ad_id = attribution.get("source_id")
    if not clid and not ad_id:
        return
    at = _aware(at) or datetime.now(timezone.utc)
    await _ensure_id(session, contact)
    key = f"ad:{clid}" if clid else f"ad:{ad_id}:{at.date().isoformat()}"
    if await _exists(session, contact.id, key[:600]):
        return
    session.add(
        ContactTouch(
            contact_id=contact.id,
            wa_number_id=contact.wa_number_id,
            kind="ad",
            key=key[:600],
            at=at,
            channel="meta_ads",
            label=ad_label(attribution.get("ad_source_app"), attribution.get("source_type"), attribution.get("source_url")),
            detail={
                "ad_id": ad_id,
                "headline": attribution.get("ad_headline"),
                "source_app": attribution.get("ad_source_app"),
                "source_url": attribution.get("source_url"),
                "ctwa_clid": clid,
            },
        )
    )


def _serialize(t: ContactTouch) -> dict:
    return {
        "kind": t.kind,
        "at": _iso(t.at),
        "channel": t.channel,
        "label": t.label,
        "detail": t.detail or {},
        "inferred": False,
    }


async def media_touches(session: AsyncSession, contact: Contact) -> list[dict]:
    """Visitas ao site e anuncios do lead, em ordem de data.

    Leads de antes desta tabela nao tem registro: o toque e montado do que o
    contato ja guarda (TL_ID ligado, anuncio da chegada) e marcado `inferred`.
    """
    from app import journey  # journey grava toques por aqui: import tardio evita o ciclo

    rows = (
        await session.execute(
            select(ContactTouch).where(ContactTouch.contact_id == contact.id).order_by(ContactTouch.at, ContactTouch.id)
        )
    ).scalars().all()
    out = [_serialize(t) for t in rows]
    keys = {t.key for t in rows}

    if contact.transaction_id and f"site:{contact.transaction_id}" not in keys:
        events = await journey.events_for(session, contact.transaction_id, contact.wa_number_id)
        summary = journey.summarize(events) if events else {"transaction_id": contact.transaction_id}
        fields = site_fields(summary)
        out.append(
            {
                "kind": "site",
                "at": _iso(fields["at"] or contact.whatsapp_arrived_at or contact.created_at),
                "channel": fields["channel"],
                "label": fields["label"],
                "detail": fields["detail"],
                "inferred": True,
            }
        )

    if (contact.ctwa_clid or contact.source_id) and not any(t.kind == "ad" for t in rows):
        out.append(
            {
                "kind": "ad",
                "at": _iso(contact.created_at),
                "channel": "meta_ads",
                "label": ad_label(contact.ad_source_app, contact.source_type, contact.source_url),
                "detail": {
                    "ad_id": contact.source_id,
                    "headline": contact.ad_headline,
                    "source_app": contact.ad_source_app,
                    "source_url": contact.source_url,
                    "ctwa_clid": contact.ctwa_clid,
                },
                "inferred": True,
            }
        )

    out.sort(key=lambda t: parse_at(t["at"]))
    return out


def _brief(touch: dict | None) -> dict | None:
    if not touch:
        return None
    return {"kind": touch["kind"], "at": touch["at"], "channel": touch["channel"], "label": touch["label"]}


async def timeline(session: AsyncSession, contact: Contact) -> dict:
    """A linha do tempo inteira do lead: midias (site/anuncio), chegada no WhatsApp e etapas."""
    media = await media_touches(session, contact)
    steps: list[dict] = [{**t, "order": 0} for t in media]
    arrived = contact.whatsapp_arrived_at or contact.created_at
    steps.append({"kind": "whatsapp", "at": _iso(arrived), "label": "Chegou no WhatsApp", "order": 1})
    for field, stage in MILESTONES:
        stamp = getattr(contact, field, None)
        if stamp:
            step = {"kind": "stage", "stage": stage, "at": _iso(stamp), "order": 2}
            if stage == "fechado" and contact.deal_value:
                step["value"] = contact.deal_value
            steps.append(step)
    steps.sort(key=lambda s: (parse_at(s["at"]), s["order"]))
    for s in steps:
        s.pop("order", None)

    kinds = {t["kind"] for t in media}
    return {
        "contact_id": contact.id,
        "touches": media,
        "steps": steps,
        "first_origin": _brief(media[0] if media else None),
        "last_origin": _brief(media[-1] if media else None),
        "site_and_ad": {"site", "ad"} <= kinds,
    }
