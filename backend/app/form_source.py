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

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import campaigns as campaigns_service
from app import numbers as numbers_service
from app import settings_store
from app.models import AdCampaign, Contact, FormResponse, WaNumber
from app.services import meta_ads

log = logging.getLogger(__name__)

PLATFORMS = {
    "fb": "Facebook", "facebook": "Facebook", "ig": "Instagram", "instagram": "Instagram",
    "an": "Audience Network", "msg": "Messenger", "messenger": "Messenger",
    "wa": "WhatsApp", "whatsapp": "WhatsApp", "threads": "Threads",
    "google": "Google", "gads": "Google", "adwords": "Google", "youtube": "YouTube",
    "tiktok": "TikTok", "linkedin": "LinkedIn", "kwai": "Kwai",
}
PAID_MEDIUMS = {"paid", "paid_social", "paidsocial", "cpc", "ppc", "cpm", "ads", "ad", "paid_search", "display"}
_ID = re.compile(r"[0-9]{8,25}")
RESOLVE_MAX = 20                 # consultas ao Meta por abertura da aba
RETRY_SECONDS = 3600             # falha com o token da linha: tenta de novo depois de 1h
_failed: dict[tuple[int, str], float] = {}
_inflight: set[tuple[int, str]] = set()
_tasks: set[asyncio.Task] = set()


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
    return value if value and _ID.fullmatch(value) else None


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
    known = await _known_for_line(session, form_number_id, ad_ids)
    missing = sorted(ad_ids - set(known))
    if missing and form_number_id:
        number = await session.get(WaNumber, form_number_id)
        if number is not None:
            # so o token da PROPRIA linha: o global da agencia le os anuncios de todos
            # os clientes, e o nome sairia pra quem nao e dono do anuncio
            own = number.overrides or {}
            cfg = numbers_service.effective_cfg(await settings_store.load(session), number)
            cfg = {**cfg, **{k: str(own.get(k) or "") for k in ("meta_ads_token", "meta_capi_token")}}
            _schedule(cfg, number.id, missing)

    return {rid: describe(p, known.get(ad_id_of(p) or ""), via) for rid, (p, via) in params_by.items()}


async def _known_for_line(session: AsyncSession, number_id: int | None, ad_ids: set[str]) -> dict[str, AdCampaign]:
    """Nome de anuncio so do que o token DA PROPRIA LINHA conseguiu ler no Meta. O id na
    URL e publico — sem isso, qualquer um colaria o id do anuncio de outro cliente e
    leria o nome."""
    if not ad_ids or not number_id:
        return {}
    cached = await campaigns_service.campaigns_for(session, ad_ids)
    return {a: row for a, row in cached.items()
            if row.status in ("resolved", "manual") and row.resolved_number_id == number_id}


async def forget_line(session: AsyncSession, number_id: int) -> None:
    """Linha excluida: solta os anuncios que ela resolveu (o id pode ser reaproveitado)."""
    for key in [k for k in _failed if k[0] == number_id]:
        _failed.pop(key, None)
    await session.execute(
        update(AdCampaign).where(AdCampaign.resolved_number_id == number_id).values(resolved_number_id=None)
    )


def _schedule(cfg: dict, number_id: int, ad_ids: list[str]) -> None:
    """Busca no Meta, com o token da linha, o nome dos anuncios da URL. Falha nao vai
    pro cache compartilhado (nao atrapalha a linha dona do anuncio): fica so aqui, por linha."""
    if not meta_ads.ads_token(cfg):
        return
    now = time.monotonic()
    todo = [a for a in ad_ids if (number_id, a) not in _inflight
            and now - _failed.get((number_id, a), -RETRY_SECONDS * 2) > RETRY_SECONDS][:RESOLVE_MAX]
    if not todo:
        return

    async def run() -> None:
        from app.db import SessionLocal

        try:
            for ad_id in todo:
                try:
                    data = await meta_ads.fetch_ad(cfg, ad_id)
                except Exception as exc:  # noqa: BLE001 — anuncio de outra conta, token sem acesso...
                    _failed[(number_id, ad_id)] = time.monotonic()
                    log.info("formulario: anuncio %s nao resolvido pela linha %s (%s)", ad_id, number_id, exc)
                    continue
                try:
                    async with SessionLocal() as session:
                        if await session.get(WaNumber, number_id) is None:
                            return  # linha excluida no meio da busca: nao carimba id que pode ser reaproveitado
                        row = await session.get(AdCampaign, ad_id)
                        if row is None:
                            row = AdCampaign(ad_id=ad_id)
                            session.add(row)
                        if not row.manual:
                            for key, value in data.items():
                                setattr(row, key, value)
                            row.status, row.error = "resolved", None
                        row.resolved_number_id = number_id
                        row.fetched_at = datetime.now(timezone.utc)
                        await session.commit()
                except Exception:  # noqa: BLE001
                    log.exception("formulario: falha gravando o anuncio %s", ad_id)
        finally:
            _inflight.difference_update((number_id, a) for a in todo)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _inflight.update((number_id, a) for a in todo)
    task = loop.create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
