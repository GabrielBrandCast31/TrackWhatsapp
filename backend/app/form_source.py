"""De onde veio cada resposta de formulario: plataforma, campanha, conjunto e anuncio.

A fonte e a URL da visita (`capi_ctx.url`), que traz as UTMs do anuncio — o Meta
preenche `utm_campaign/utm_term/utm_content` com nomes (`{{ad.name}}`) ou ids
(`{{ad.id}}`). Id de anuncio vira nome pelo cache de campanhas (`AdCampaign`),
o mesmo da aba CRM; o que ainda nao foi resolvido aparece pelo id e e mandado
resolver em segundo plano (precisa do token de anuncios da linha).

Sem UTM na URL (formulario embutido num site), vale a jornada do lead ligado a
resposta pelo mesmo TL_ID.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app import campaigns as campaigns_service
from app import numbers as numbers_service
from app import settings_store
from app.models import AdCampaign, Contact, FormResponse, WaNumber

PLATFORMS = {
    "fb": "Facebook", "facebook": "Facebook", "ig": "Instagram", "instagram": "Instagram",
    "an": "Audience Network", "msg": "Messenger", "messenger": "Messenger",
    "wa": "WhatsApp", "whatsapp": "WhatsApp", "threads": "Threads",
    "google": "Google", "gads": "Google", "adwords": "Google", "youtube": "YouTube",
    "tiktok": "TikTok", "linkedin": "LinkedIn", "kwai": "Kwai",
}
PAID_MEDIUMS = {"paid", "paid_social", "paidsocial", "cpc", "ppc", "cpm", "ads", "ad", "paid_search", "display"}
_ID = re.compile(r"^\d{8,}$")


def url_params(url: str | None) -> dict:
    """UTMs e click ids da URL. `tm_source` (UTM digitada sem o "u") vale como utm_source."""
    try:
        query = parse_qs(urlsplit(url or "").query)
    except ValueError:
        return {}
    out = {}
    for key, values in query.items():
        value = (values[0] if values else "").strip()
        if not value:
            continue
        key = key.lower()
        if key == "tm_source":
            key = "utm_source"
        if key.startswith("utm_") or key in ("fbclid", "gclid", "wbraid", "gbraid", "ttclid"):
            out.setdefault(key, value[:300])
    return out


def journey_params(utm: dict | None) -> dict:
    """last_utm da jornada (chaves sem o prefixo utm_) no formato da URL."""
    return {f"utm_{k}": str(v)[:300] for k, v in (utm or {}).items() if v and k in
            ("source", "medium", "campaign", "content", "term", "id")}


def _id(value: str | None) -> str | None:
    return value if value and _ID.match(value) else None


def ad_id_of(params: dict) -> str | None:
    return _id(params.get("utm_content"))


def describe(params: dict, campaign: AdCampaign | None = None, via: str | None = None) -> dict:
    src = (params.get("utm_source") or "").lower()
    medium = (params.get("utm_medium") or "").lower()
    platform = PLATFORMS.get(src) or (params.get("utm_source") or None)
    if not platform:
        if params.get("fbclid"):
            platform = "Meta"
        elif params.get("gclid") or params.get("wbraid") or params.get("gbraid"):
            platform = "Google"
        elif params.get("ttclid"):
            platform = "TikTok"
    ad_id = ad_id_of(params)
    resolved = campaign is not None and campaign.status in ("resolved", "manual")
    camp = (campaign.campaign_name if resolved else None) or params.get("utm_campaign")
    adset = (campaign.adset_name if resolved else None) or params.get("utm_term")
    ad = (campaign.ad_name if resolved else None) or params.get("utm_content")
    paid = bool(medium in PAID_MEDIUMS or params.get("fbclid") or params.get("gclid") or params.get("wbraid")
                or params.get("gbraid") or params.get("ttclid") or ad_id)
    return {
        "platform": platform,
        "paid": paid,
        "campaign": camp,
        "adset": adset,
        "ad": ad,
        "ad_id": ad_id,
        # ainda so o id (nome nao resolvido no Meta)
        "pending": bool(any(_id(x) for x in (camp, adset, ad)) and not resolved),
        "via": via,
    }


async def sources_for(session: AsyncSession, form_number_id: int | None, rows: list[FormResponse]) -> dict[int, dict]:
    """Origem de cada resposta (id -> origem). Agenda a resolucao dos anuncios sem nome."""
    contact_ids = {r.contact_id for r in rows if r.contact_id}
    contacts: dict[int, Contact] = {}
    if contact_ids:
        from sqlalchemy import select

        found = (await session.execute(select(Contact).where(Contact.id.in_(contact_ids)))).scalars().all()
        contacts = {c.id: c for c in found}

    params_by: dict[int, tuple[dict, str | None]] = {}
    for r in rows:
        params = url_params((r.capi_ctx or {}).get("url"))
        via = "url" if params else None
        has_utm = any(k.startswith("utm_") for k in params)
        c = contacts.get(r.contact_id or 0)
        if not has_utm and c is not None and r.transaction_id and c.transaction_id == r.transaction_id and c.last_utm:
            params = {**journey_params(c.last_utm), **params}
            via = "jornada"
        params_by[r.id] = (params, via)

    ad_ids = {ad_id_of(p) for p, _ in params_by.values()} - {None}
    known = await campaigns_service.campaigns_for(session, ad_ids)
    missing = [a for a in ad_ids if campaigns_service._stale(known.get(a))]
    if missing and form_number_id:
        number = await session.get(WaNumber, form_number_id)
        if number is not None:
            cfg = numbers_service.effective_cfg(await settings_store.load(session), number)
            campaigns_service.schedule_resolve(cfg, missing)

    return {rid: describe(p, known.get(ad_id_of(p) or ""), via) for rid, (p, via) in params_by.items()}
