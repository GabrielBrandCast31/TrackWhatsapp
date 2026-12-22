"""Linhas de WhatsApp na Evolution API: cadastro, pareamento e Pixel/token.

Cada linha aqui e uma instancia da Evolution + o destino Meta dela (Pixel/Dataset
e token da Conversions API). E o unico cadastro que a tela principal pede.
"""

import logging
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import access, journey, meta_link
from app import numbers as numbers_service
from app import phones, settings_store
from app.db import get_session
from app.models import Contact, Conversion, KeywordRule, WaNumber
from app.services import evolution, meta_app
from app.services.dispatch import enabled_destinations

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/evolution", tags=["evolution"])

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:3031")

# Endereco que a EVOLUTION usa pra chamar a gente — que nao e necessariamente o
# endereco publico da aplicacao. Quando as duas rodam no mesmo Docker, a entrega
# pode ir pela rede interna (http://backend:8000) e nao depende de tunel, de DNS
# publico nem de TLS.
#
# Existe porque o contrario ja custou caro: com so o PUBLIC_BASE_URL, o webhook
# ficou registrado num endereco de ngrok que morreu junto com o terminal, e a
# Evolution passou dias tentando entregar num host que nao respondia. O sintoma
# na tela era "nao chega mensagem nova", sem nenhum erro do nosso lado — porque
# de fato nada chegava ate aqui.
EVOLUTION_CALLBACK_BASE_URL = os.getenv("EVOLUTION_CALLBACK_BASE_URL", "").strip()

# campos do destino Meta que a linha guarda em `overrides`
META_FIELDS = (
    "meta_dataset_id",
    "meta_capi_token",
    "meta_test_event_code",
    "meta_page_id",
    "meta_instagram_id",
    "meta_waba_id",
    "meta_ads_token",
    "meta_app_id",
    "meta_app_secret",
)
# segredo: vazio no formulario significa "mantem o atual"
_META_SECRETS = ("meta_capi_token", "meta_ads_token", "meta_app_secret")


def _webhook_path(number: WaNumber) -> str:
    return f"/webhook/evolution/{number.id}/{number.webhook_token or ''}"


def webhook_url_for(number: WaNumber) -> str:
    """URL que vai REGISTRADA na instancia — a que a Evolution chama de fato.

    O token na URL e o que autentica o POST.
    """
    base = (EVOLUTION_CALLBACK_BASE_URL or PUBLIC_BASE_URL).rstrip("/")
    return f"{base}{_webhook_path(number)}"


def public_webhook_url_for(number: WaNumber) -> str:
    """A mesma rota pelo endereco publico — o que vale pra uma Evolution de fora."""
    return f"{PUBLIC_BASE_URL.rstrip('/')}{_webhook_path(number)}"


def serialize(number: WaNumber, counts: dict | None = None, cfg: dict | None = None) -> dict:
    overrides = number.overrides or {}
    token = overrides.get("meta_capi_token") or ""
    ads_token = overrides.get("meta_ads_token") or ""
    app_secret = overrides.get("meta_app_secret") or ""
    return {
        "id": number.id,
        "label": number.label,
        "channel": number.channel,
        "instance": number.evo_instance,
        "base_url": number.evo_base_url,
        # Cloud API nao tem sessao para cair: "conectada" = tem token e Phone Number ID
        "state": number.evo_state if number.channel == "evolution" else (
            "connected" if number.access_token and number.phone_number_id else "sem token"),
        "owner_jid": number.evo_owner_jid,
        "display_phone_number": number.display_phone_number,
        "verified_name": number.verified_name,
        "last_checked_at": number.last_checked_at,
        "last_error": number.last_error,
        "active": number.active,
        "is_default": number.is_default,
        "note": number.note,
        "created_at": number.created_at,
        "webhook_url": webhook_url_for(number),
        "webhook_public_url": public_webhook_url_for(number),
        # segredos nunca voltam em claro — so a marca de que existem
        "api_key__set": bool(number.evo_api_key),
        "api_key__hint": f"...{number.evo_api_key[-4:]}" if (number.evo_api_key or "") else "",
        "meta_dataset_id": overrides.get("meta_dataset_id") or "",
        "meta_test_event_code": overrides.get("meta_test_event_code") or "",
        "meta_page_id": overrides.get("meta_page_id") or "",
        "meta_instagram_id": overrides.get("meta_instagram_id") or "",
        "meta_waba_id": overrides.get("meta_waba_id") or "",
        "meta_capi_token__set": bool(token),
        "meta_capi_token__hint": f"...{token[-4:]}" if len(token) >= 4 else "",
        "meta_ads_token__set": bool(ads_token),
        "meta_ads_token__hint": f"...{ads_token[-4:]}" if len(ads_token) >= 4 else "",
        "meta_app_id": overrides.get("meta_app_id") or "",
        "meta_app_secret__set": bool(app_secret),
        "meta_app_secret__hint": f"...{app_secret[-4:]}" if len(app_secret) >= 4 else "",
        # so o que a linha sobrescreve do mapa padrao objetivo -> evento
        "objective_events": overrides.get("objective_events") or {},
        "enabled_destinations": enabled_destinations(cfg) if cfg else [],
        "counts": counts or {},
        # vinculo com a Cloud API: qualidade do numero e disparo por template
        "meta_phone_number_id": number.meta_phone_number_id or "",
        "meta_business_account_id": number.business_account_id or "",
        "meta_access_token__set": bool(number.access_token),
        "meta_access_token__hint": f"...{number.access_token[-4:]}" if len(number.access_token or "") >= 4 else "",
        **meta_link.quality_of(number),
    }


class InstanceIn(BaseModel):
    label: str = Field(min_length=1)
    instance: str = Field(min_length=1)
    base_url: str | None = None
    api_key: str | None = None
    meta_dataset_id: str | None = None
    meta_capi_token: str | None = None
    meta_test_event_code: str | None = None
    meta_page_id: str | None = None
    meta_instagram_id: str | None = None
    meta_waba_id: str | None = None
    meta_ads_token: str | None = None
    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    objective_events: dict[str, str] | None = None
    note: str | None = None
    active: bool = True
    is_default: bool = False
    # cria a instancia na Evolution junto com a linha, em vez de exigir que
    # alguem crie por fora (painel da Evolution, curl) antes de cadastrar aqui
    create_on_evolution: bool = False


class InstancePatch(BaseModel):
    label: str | None = None
    instance: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    meta_dataset_id: str | None = None
    meta_capi_token: str | None = None
    meta_test_event_code: str | None = None
    meta_page_id: str | None = None
    meta_instagram_id: str | None = None
    meta_waba_id: str | None = None
    meta_ads_token: str | None = None
    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    objective_events: dict[str, str] | None = None
    note: str | None = None
    active: bool | None = None
    is_default: bool | None = None
    rotate_webhook_token: bool = False
    # vinculo com o mesmo numero na Cloud API (qualidade + disparo por template)
    meta_phone_number_id: str | None = None
    meta_business_account_id: str | None = None
    meta_access_token: str | None = None  # vazio = mantem o atual
    clear_meta_link: bool = False


def _apply_meta(number: WaNumber, payload: InstanceIn | InstancePatch) -> None:
    """Pixel e token viram override da linha. Token vazio mantem o que estava."""
    overrides = dict(number.overrides or {})
    for field in META_FIELDS:
        value = getattr(payload, field, None)
        if value is None:
            continue
        if field in _META_SECRETS and value == "":
            continue  # nao apaga segredo por omissao
        overrides[field] = value.strip()
    if overrides.get("meta_app_id") and not str(overrides["meta_app_id"]).isdigit():
        raise HTTPException(
            status_code=400,
            detail="App ID é o número do app (developers.facebook.com → seu app → Configurações → Básico).",
        )
    if payload.objective_events is not None:
        # guarda so o que foi escolhido; objetivo sem evento volta para o padrao
        from app.services.rules import NO_EVENT, event_name_error

        chosen = {k: v.strip() for k, v in payload.objective_events.items() if v and v.strip()}
        for event in chosen.values():
            if event == NO_EVENT or (error := event_name_error(event)):
                raise HTTPException(status_code=400, detail=error or "Escolha um evento para o objetivo.")
        overrides["objective_events"] = chosen
    # com pixel e token na linha, o destino Meta esta ligado pra ela
    if overrides.get("meta_dataset_id") and overrides.get("meta_capi_token"):
        overrides["meta_capi_enabled"] = True
    number.overrides = overrides


def _apply_meta_link(number: WaNumber, payload: InstancePatch) -> None:
    """Phone Number ID / WABA / token da Meta pra essa linha Evolution."""
    if payload.clear_meta_link:
        number.meta_phone_number_id = None
        number.business_account_id = None
        number.access_token = None
        number.quality_rating = None
        number.messaging_limit_tier = None
        number.meta_status = None
        number.quality_checked_at = None
        number.quality_error = None
        return
    if payload.meta_phone_number_id is not None:
        pnid = payload.meta_phone_number_id.strip()
        if pnid and not pnid.isdigit():
            raise HTTPException(
                status_code=400,
                detail="Phone Number ID é o ID numérico da Meta (WhatsApp Manager → Números), não o telefone.",
            )
        if pnid != (number.meta_phone_number_id or ""):
            # outro numero: a qualidade guardada era do anterior
            number.quality_rating = number.messaging_limit_tier = number.meta_status = None
            number.quality_checked_at = None
            number.quality_error = None
        number.meta_phone_number_id = pnid or None
    if payload.meta_business_account_id is not None:
        waba = payload.meta_business_account_id.strip()
        # vai no caminho da Graph API (`/{waba}/message_templates`): so o ID numerico
        if waba and not waba.isdigit():
            raise HTTPException(
                status_code=400,
                detail="WhatsApp Business Account ID é o ID numérico da conta na Meta (WhatsApp Manager).",
            )
        number.business_account_id = waba or None
    if payload.meta_access_token:
        number.access_token = payload.meta_access_token.strip()


async def _counts(session: AsyncSession, number_id: int) -> dict:
    contacts = (
        await session.execute(select(func.count(Contact.id)).where(Contact.wa_number_id == number_id))
    ).scalar_one()
    conversions = (
        await session.execute(
            select(func.count(Conversion.id))
            .join(Contact, Contact.id == Conversion.contact_id)
            .where(Contact.wa_number_id == number_id)
        )
    ).scalar_one()
    rules = (
        await session.execute(
            select(func.count(KeywordRule.id)).where(KeywordRule.wa_number_id == number_id)
        )
    ).scalar_one()
    return {"contacts": contacts, "conversions": conversions, "rules": rules}


async def _require(session: AsyncSession, number_id: int) -> WaNumber:
    number = await session.get(WaNumber, number_id)
    if number is None or number.channel != "evolution" or not access.can_see(number.id):
        raise HTTPException(status_code=404, detail="Instância não encontrada.")
    return number


async def _require_any(session: AsyncSession, number_id: int) -> WaNumber:
    """Qualquer linha (Evolution ou Cloud API): para o que e de rastreamento —
    Pixel, token, app da Meta, teste de disparo — que nao depende do canal."""
    number = await session.get(WaNumber, number_id)
    if number is None or not access.can_see(number.id):
        raise HTTPException(status_code=404, detail="Linha não encontrada.")
    return number


async def _cfg(session: AsyncSession, number: WaNumber) -> dict:
    return numbers_service.effective_cfg(await settings_store.load(session), number)


@router.get("/instances")
async def list_instances(
    all: bool = Query(default=False, description="inclui as linhas da Cloud API (seletor do topo)"),
    session: AsyncSession = Depends(get_session),
):
    rows = await numbers_service.list_numbers(session, channel=None if all else "evolution")
    # cada usuario ve so as linhas (clientes) dele; admin ve todas
    rows = [n for n in rows if access.can_see(n.id)]
    global_cfg = await settings_store.load(session)
    return [
        serialize(n, await _counts(session, n.id), numbers_service.effective_cfg(global_cfg, n))
        for n in rows
    ]


@router.get("/defaults")
async def defaults(session: AsyncSession = Depends(get_session)):
    """URL/apikey globais e catalogo de eventos — pre-enche o formulario."""
    cfg = await settings_store.load(session)
    from app.services.rules import EVENT_CATALOG

    return {
        "base_url": cfg.get("evo_base_url") or "",
        "api_key__set": bool(cfg.get("evo_api_key")),
        "webhook_base": PUBLIC_BASE_URL.rstrip("/"),
        "webhook_callback_base": (EVOLUTION_CALLBACK_BASE_URL or PUBLIC_BASE_URL).rstrip("/"),
        "events": list(EVENT_CATALOG),
        "webhook_events": list(evolution.WEBHOOK_EVENTS),
    }


@router.get("/available")
async def available_instances(
    base_url: str | None = Query(default=None),
    api_key: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
):
    """Instancias que existem na Evolution, pra tela oferecer em vez de texto livre.

    Aceita URL/apikey por query porque o formulario precisa consultar ANTES de a
    linha existir; sem elas, cai nas globais.
    """
    cfg = dict(await settings_store.load(session))
    if base_url:
        cfg["evo_base_url"] = base_url.strip()
    if api_key:
        cfg["evo_api_key"] = api_key.strip()

    lines = await numbers_service.list_numbers(session, channel="evolution")
    taken = {n.evo_instance for n in lines if n.evo_instance}
    # instancia cadastrada por outro usuario nem aparece pra quem nao e dono dela
    hidden = {n.evo_instance for n in lines if n.evo_instance and not access.can_see(n.id)}
    try:
        rows = await evolution.list_instances(cfg)
    except evolution.EvolutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # `registered` deixa a tela separar o que ja tem linha do que esta livre
    return [{**row, "registered": row["name"] in taken} for row in rows if row["name"] not in hidden]


@router.post("/instances")
async def create_instance(payload: InstanceIn, session: AsyncSession = Depends(get_session)):
    instance = payload.instance.strip()
    if await numbers_service.by_evo_instance(session, instance):
        raise HTTPException(status_code=400, detail=f"A instância '{instance}' já está cadastrada.")

    global_cfg = await settings_store.load(session)
    first_line = not await numbers_service.list_numbers(session)
    number = WaNumber(
        label=payload.label.strip(),
        channel="evolution",
        phone_number_id=numbers_service.evo_routing_key(instance),
        evo_instance=instance,
        evo_base_url=(payload.base_url or global_cfg.get("evo_base_url") or "").strip() or None,
        evo_api_key=(payload.api_key or global_cfg.get("evo_api_key") or "").strip() or None,
        webhook_token=secrets.token_urlsafe(18),
        site_key=journey.new_site_key(),
        active=payload.active,
        note=payload.note,
        overrides={},
    )
    _apply_meta(number, payload)

    if payload.create_on_evolution:
        # antes de gravar a linha: se a criacao falhar, nao fica linha apontando
        # pra instancia que nao existe — o estado que dava 404 so no QR.
        await _ensure_on_evolution(numbers_service.effective_cfg(global_cfg, number), instance)

    session.add(number)
    await session.flush()

    # a primeira linha cadastrada vira a padrao: e ela que atende quando nenhuma
    # linha esta selecionada na tela.
    if payload.is_default or first_line:
        await numbers_service.set_default(session, number)
    # quem cadastra a linha fica dono dela (admin ja ve todas)
    user = access.current_user()
    if user is not None and user.role != "admin":
        await access.grant(session, user.id, number.id)
    await session.commit()
    await session.refresh(number)
    return serialize(number, await _counts(session, number.id), await _cfg(session, number))


async def _ensure_on_evolution(cfg: dict, instance: str) -> dict:
    """Cria a instancia se ela ainda nao existir. Idempotente de proposito:
    o botao pode ser clicado duas vezes, e criar de novo daria erro de nome em uso."""
    try:
        existing = {row["name"] for row in await evolution.list_instances(cfg)}
        if instance in existing:
            return {"created": False, "instance": instance}
        created = await evolution.create_instance(cfg, instance)
        log.info("evolution: instancia %s criada", instance)
        return {"created": True, "instance": created.get("name") or instance, "state": created.get("state")}
    except evolution.EvolutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/instances/{number_id}/provision")
async def provision_instance(number_id: int, session: AsyncSession = Depends(get_session)):
    """Cria na Evolution a instancia que esta linha aponta.

    Resolve a linha que ja foi cadastrada com um nome que nao existe lá — o caso
    que antes so aparecia como `404 The "x" instance does not exist` no QR.
    """
    number = await _require(session, number_id)
    if not number.evo_instance:
        raise HTTPException(status_code=400, detail="Esta linha não tem nome de instância.")
    return await _ensure_on_evolution(await _cfg(session, number), number.evo_instance)


@router.patch("/instances/{number_id}")
async def patch_instance(
    number_id: int, payload: InstancePatch, session: AsyncSession = Depends(get_session)
):
    number = await _require_any(session, number_id)
    if number.channel != "evolution":
        # linha da Cloud API: daqui so o rastreamento (Pixel, tokens, app,
        # objetivo -> evento). Credencial da linha fica em Conexão → Cloud API.
        touched = {k for k, v in payload.model_dump(exclude_unset=True).items() if v not in (None, False)}
        allowed = set(META_FIELDS) | {"objective_events"}
        if touched - allowed:
            raise HTTPException(
                status_code=400,
                detail="Linha da Cloud API: edite a conexão em Conexão → Cloud API oficial.",
            )
        _apply_meta(number, payload)
        await session.commit()
        await session.refresh(number)
        return serialize(number, await _counts(session, number.id), await _cfg(session, number))

    if payload.instance and payload.instance.strip() != number.evo_instance:
        instance = payload.instance.strip()
        clash = await numbers_service.by_evo_instance(session, instance)
        if clash and clash.id != number.id:
            raise HTTPException(status_code=400, detail=f"A instância '{instance}' já está cadastrada.")
        number.evo_instance = instance
        number.phone_number_id = numbers_service.evo_routing_key(instance)

    if payload.label is not None:
        number.label = payload.label.strip() or number.label
    if payload.base_url is not None:
        number.evo_base_url = payload.base_url.strip() or None
    if payload.api_key:  # vazio = mantem a atual
        number.evo_api_key = payload.api_key.strip()
    if payload.note is not None:
        number.note = payload.note
    if payload.active is not None:
        number.active = payload.active
    if payload.rotate_webhook_token:
        number.webhook_token = secrets.token_urlsafe(18)
    _apply_meta(number, payload)
    _apply_meta_link(number, payload)

    if payload.is_default:
        await numbers_service.set_default(session, number)

    await session.commit()
    await session.refresh(number)
    return serialize(number, await _counts(session, number.id), await _cfg(session, number))


class MetaAppCheck(BaseModel):
    # troca token de pessoa de curta duracao pelo de ~60 dias e grava na linha
    extend: bool = False


@router.post("/instances/{number_id}/meta-app/check")
async def check_meta_app(
    number_id: int, payload: MetaAppCheck | None = None, session: AsyncSession = Depends(get_session)
):
    """Confere App ID + chave, os tokens (de qual app, tipo, validade,
    permissoes) e se o token da CAPI alcanca o Pixel."""
    number = await _require_any(session, number_id)
    cfg = await _cfg(session, number)
    if not meta_app.configured(cfg):
        raise HTTPException(status_code=400, detail="Preencha e salve o App ID e a Chave secreta do app.")
    extended: list[str] = []
    if payload and payload.extend:
        overrides = dict(number.overrides or {})
        for field in ("meta_capi_token", "meta_ads_token"):
            token = overrides.get(field)  # so o que e da linha, nunca o global
            if not token:
                continue
            try:
                info = await meta_app.debug_token(cfg, token)
                if info["valid"] and meta_app.short_lived(info):
                    overrides[field] = (await meta_app.extend(cfg, token))["access_token"]
                    extended.append(field)
            except meta_app.AppError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if extended:
            number.overrides = overrides
            await session.commit()
            cfg = await _cfg(session, number)
    # so os tokens e o Pixel da propria linha: o global nao passa pelo app de
    # quem configura a linha (debug_token revelaria app, permissoes e validade)
    own = number.overrides or {}
    cfg = {**cfg, **{k: own.get(k) or "" for k in ("meta_capi_token", "meta_ads_token", "meta_dataset_id")}}
    result = await meta_app.check(cfg)
    result["extended"] = extended
    return result


@router.get("/instances/{number_id}/meta-test/leads")
async def meta_test_leads(number_id: int, session: AsyncSession = Depends(get_session)):
    """Leads de anuncio da linha, para escolher com qual testar o disparo."""
    from app import meta_test

    number = await _require_any(session, number_id)
    return [meta_test.serialize_lead(c) for c in await meta_test.ad_leads(session, number.id)]


class MetaTestIn(BaseModel):
    event_name: str = "Lead"
    test_event_code: str = ""
    contact_id: int | None = None


@router.post("/instances/{number_id}/meta-test")
async def meta_test_fire(number_id: int, payload: MetaTestIn, session: AsyncSession = Depends(get_session)):
    """Dispara um evento de TESTE (com test_event_code) para o Pixel da linha."""
    from app import meta_test
    from app.services.rules import NO_EVENT, event_name_error

    number = await _require_any(session, number_id)
    event = (payload.event_name or "").strip()
    if event == NO_EVENT or event.startswith("__") or (error := event_name_error(event)):
        raise HTTPException(status_code=400, detail="Escolha um evento para testar." if event.startswith("__") else error)
    code = payload.test_event_code.strip()
    if code and code != (number.overrides or {}).get("meta_test_event_code"):
        # o codigo do Pixel nao muda: fica salvo para o proximo teste
        number.overrides = {**(number.overrides or {}), "meta_test_event_code": code}
        await session.commit()
    cfg = await _cfg(session, number)
    try:
        return await meta_test.run(
            session, number, cfg, event_name=event,
            test_code=code or (cfg.get("meta_test_event_code") or "").strip(),
            contact_id=payload.contact_id,
        )
    except meta_test.TestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/instances/{number_id}", status_code=204)
async def delete_instance(
    number_id: int,
    purge: bool = Query(default=False, description="apaga tambem os leads dessa linha"),
    session: AsyncSession = Depends(get_session),
):
    number = await _require(session, number_id)
    contacts = (
        (await session.execute(select(Contact).where(Contact.wa_number_id == number.id))).scalars().all()
    )
    for contact in contacts:
        if purge:
            await session.delete(contact)
        else:
            # base preservada: o lead fica sem dono e continua visivel em "todas as linhas"
            contact.wa_number_id = None
    rules = (
        (await session.execute(select(KeywordRule).where(KeywordRule.wa_number_id == number.id)))
        .scalars()
        .all()
    )
    for rule in rules:
        await session.delete(rule)  # regra e da linha: sem a linha, nao ha o que casar

    # nome de anuncio resolvido pelo token desta linha nao passa pra um id reciclado
    from app import form_source

    await form_source.forget_line(session, number.id)
    was_default = number.is_default
    await session.delete(number)
    await session.commit()

    if was_default:
        remaining = await numbers_service.list_numbers(session, only_active=True)
        if remaining:
            await numbers_service.set_default(session, remaining[0])
            await session.commit()


# ---------------------------------------------------------------------------
# pareamento e webhook
# ---------------------------------------------------------------------------


@router.get("/instances/{number_id}/status")
async def instance_status(number_id: int, session: AsyncSession = Depends(get_session)):
    """Estado real da instancia na Evolution, e guarda o resultado na linha."""
    number = await _require(session, number_id)
    cfg = await _cfg(session, number)

    from datetime import datetime, timezone

    out: dict = {"number_id": number.id, "configured": bool(number.evo_base_url and number.evo_api_key)}
    try:
        info = await evolution.fetch_instance(cfg)
        state = (info.get("state") or "").lower()
        number.evo_state = state or None
        number.evo_owner_jid = info.get("owner_jid")
        number.verified_name = info.get("profile_name") or number.verified_name
        if info.get("owner_jid"):
            digits = "".join(c for c in str(info["owner_jid"]).split("@")[0] if c.isdigit())
            number.display_phone_number = f"+{digits}" if digits else number.display_phone_number
        number.last_error = None
        out.update(
            {
                "connected": state in ("open", "connected"),
                "state": state,
                "owner_jid": info.get("owner_jid"),
                "profile_name": info.get("profile_name"),
                "errors": [],
            }
        )
    except Exception as exc:  # noqa: BLE001 — o erro da Evolution e o produto aqui
        number.last_error = str(exc)
        out.update({"connected": False, "state": None, "errors": [str(exc)]})

    try:
        webhook = await evolution.find_webhook(cfg)
        current = webhook.get("url") if isinstance(webhook, dict) else None
        if isinstance(webhook, dict) and isinstance(webhook.get("webhook"), dict):
            current = webhook["webhook"].get("url")
        out["webhook_configured"] = current
        out["webhook_matches"] = (current or "").rstrip("/") == webhook_url_for(number).rstrip("/")
    except Exception as exc:  # noqa: BLE001
        out["webhook_configured"] = None
        out["webhook_error"] = str(exc)

    number.last_checked_at = datetime.now(timezone.utc)
    await session.commit()
    out["webhook_url"] = webhook_url_for(number)
    out["webhook_public_url"] = public_webhook_url_for(number)
    return out


@router.post("/instances/{number_id}/quality")
async def instance_quality(number_id: int, session: AsyncSession = Depends(get_session)):
    """Qualidade do numero na Meta (verde/amarelo/vermelho), limite de envio e status.

    So existe se o numero tambem estiver registrado na Cloud API — a Evolution
    sozinha nao tem esse dado.
    """
    number = await _require(session, number_id)
    if not meta_link.has_meta(number):
        raise HTTPException(
            status_code=400,
            detail="Vincule o Phone Number ID e o Access Token da Meta nesta linha para consultar a qualidade.",
        )
    cfg = meta_link.cloud_cfg(await settings_store.load(session), number)
    return await meta_link.refresh_quality(session, number, cfg)


@router.post("/instances/{number_id}/connect")
async def instance_connect(number_id: int, session: AsyncSession = Depends(get_session)):
    """QR code / codigo de pareamento para conectar o WhatsApp nessa instancia."""
    number = await _require(session, number_id)
    try:
        return await evolution.connect(await _cfg(session, number))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/instances/{number_id}/webhook")
async def instance_set_webhook(number_id: int, session: AsyncSession = Depends(get_session)):
    """Aponta o webhook da instancia pra ca. Sem isso nada de rastreio chega."""
    number = await _require(session, number_id)
    if not number.webhook_token:
        number.webhook_token = secrets.token_urlsafe(18)
        await session.commit()
    url = webhook_url_for(number)
    try:
        raw = await evolution.set_webhook(await _cfg(session, number), url)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"webhook_url": url, "events": list(evolution.WEBHOOK_EVENTS), "response": raw}


class SendTest(BaseModel):
    to: str
    body: str = "Teste de conexão da plataforma de rastreamento."


@router.post("/instances/{number_id}/send-test")
async def instance_send_test(
    number_id: int, payload: SendTest, session: AsyncSession = Depends(get_session)
):
    number = await _require(session, number_id)
    # `to_e164` poe o DDI em numero nacional de 10/11 digitos com DDD valido.
    # Sem isso, digitar "31971319392" (sem o 55) chega na Evolution como um numero
    # que nao existe, e o erro fala de `exists: False` em vez do DDI que faltou.
    e164 = phones.to_e164(payload.to)
    if not e164:
        raise HTTPException(
            status_code=400,
            detail="Número inválido. Use DDI + DDD + número — ex.: 5531971319392.",
        )
    to = phones.digits(e164)
    if not payload.body.strip():
        raise HTTPException(status_code=400, detail="A mensagem não pode ficar vazia.")
    try:
        return await evolution.send_text(await _cfg(session, number), to, payload.body)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class SimulateIn(BaseModel):
    wa_id: str = "5511999998888"
    name: str = "Lead de Teste"
    text: str = "Olá! Vim pelo anúncio."
    ctwa_clid: str | None = "ARAySIMULADOclid1234567890"
    ad_id: str | None = "120210000000000000"
    source_url: str | None = "https://fb.me/simulado?utm_source=meta&utm_campaign=teste"
    from_me: bool = False


@router.post("/instances/{number_id}/simulate")
async def instance_simulate(
    number_id: int, payload: SimulateIn, session: AsyncSession = Depends(get_session)
):
    """Injeta um payload identico ao da Evolution — valida o fluxo inteiro sem anuncio no ar."""
    from app.evolution_ingest import build_simulated_payload, ingest_event

    number = await _require(session, number_id)
    fake = build_simulated_payload(
        instance=number.evo_instance or "simulado",
        wa_id="".join(c for c in payload.wa_id if c.isdigit()) or "5511999998888",
        name=payload.name,
        text=payload.text,
        ctwa_clid=payload.ctwa_clid,
        ad_id=payload.ad_id,
        source_url=payload.source_url,
        from_me=payload.from_me,
    )
    result = await ingest_event(session, fake, number)
    return {"simulated": True, **result}
