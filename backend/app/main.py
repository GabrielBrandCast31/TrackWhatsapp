"""Rastreador de jornada do lead: anuncio -> site -> WhatsApp -> lead -> conversao.

A tag do site (`/t/tl.js`) da a cada visitante um TL_ID e grava a navegacao em
`tracking_events`; quando a conversa chega no WhatsApp, o TL_ID anexado ao
clique liga o lead a jornada e recupera de qual anuncio ele veio (app.journey).

Fluxo do anuncio Click to WhatsApp (sem site no meio): anuncio Click to WhatsApp -> a pessoa manda mensagem -> a **Evolution API**
entrega a mensagem crua no nosso webhook, com o `ctwaClid` do anuncio -> o lead
fica gravado com a atribuicao -> quando o ATENDENTE responde com a palavra-chave
configurada, o evento sai pro Meta com o valor certo.

Duas superficies:

* tela principal — conectar a instancia da Evolution, informar Pixel + token da
  Conversions API e cadastrar as regras de palavra-chave (com simulador);
* area de admin — prospeccao no mapa, CRM global, abordagem ativa, Cloud API e
  destinos extras (Google Ads, webhook generico), so pra perfil admin.

O painel inteiro fica atras de login (JWT; veja app.auth): sem token valido, /api
responde 401. Publicos so o /api/health, o /api/auth/login e os /webhook/*, que a
Evolution e a Meta chamam e que se autenticam por conta propria.

A plataforma atende VARIAS linhas ao mesmo tempo: cada linha e uma instancia da
Evolution com Pixel, token e regras proprios.
"""

import asyncio
import logging
import os

from fastapi import Depends, FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select

from app import auth, auto_sync
from app import numbers as numbers_service
from app import state_watch, superadmin
from app.db import SessionLocal, init_db
from app.models import Contact, Conversion, Dispatch, KeywordRule, Outreach, Prospect, TrackingEvent
from app.routers import attendance as attendance_router
from app.routers import auth as auth_router
from app.routers import broadcasts as broadcasts_router
from app.routers import collect as collect_router
from app.routers import config as config_router
from app.routers import contacts as contacts_router
from app.routers import conversions as conversions_router
from app.routers import crm as crm_router
from app.routers import demands as demands_router
from app.routers import evolution as evolution_router
from app.routers import forms as forms_router
from app.routers import journeys as journeys_router
from app.routers import meta as meta_router
from app.routers import numbers as numbers_router
from app.routers import prospecting as prospecting_router
from app.routers import rules as rules_router
from app.routers import superadmin as superadmin_router
from app.routers import webhook as webhook_router

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
# o httpx loga cada URL em INFO — e chamada da Graph leva o token na query
logging.getLogger("httpx").setLevel(logging.WARNING)

app = FastAPI(title="Rastreador de Jornada do Lead", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# A protecao mora aqui, no include: qualquer rota nova desses routers ja nasce
# fechada, sem depender de alguem lembrar de decorar a funcao.
_logged_in = [Depends(auth.require_user)]
_admin_only = [Depends(auth.require_admin)]

# login: as unicas rotas de /api que respondem sem token (o proprio router fecha
# /me, /password e o cadastro de usuarios)
app.include_router(auth_router.router)

# --- rastreamento: o que a tela principal usa, pra qualquer usuario logado ---
# formulario publico (/f/{slug} consome estas) ANTES do painel de formularios
app.include_router(forms_router.public_router)
app.include_router(journeys_router.router, dependencies=_logged_in)
app.include_router(forms_router.router, dependencies=_logged_in)
app.include_router(attendance_router.router, dependencies=_logged_in)
app.include_router(evolution_router.router, dependencies=_logged_in)
app.include_router(rules_router.router, dependencies=_logged_in)
app.include_router(crm_router.router, dependencies=_logged_in)
app.include_router(broadcasts_router.router, dependencies=_logged_in)
app.include_router(contacts_router.router, dependencies=_logged_in)
app.include_router(conversions_router.router, dependencies=_logged_in)
# painel de demandas: o router decide quem ve e quem edita cada uma
app.include_router(demands_router.router, dependencies=_logged_in)
# conexao com o Facebook por OAuth, por linha (o router confere o acesso a linha)
app.include_router(meta_router.router, dependencies=_logged_in)

# --- so admin (prospeccao, Cloud API, destinos extras) ---
app.include_router(config_router.router, dependencies=_admin_only)
app.include_router(numbers_router.router, dependencies=_admin_only)
# a parte de conectar um numero da Cloud API fica na aba Conexao, com escopo por usuario
app.include_router(numbers_router.lines_router, dependencies=_logged_in)
app.include_router(prospecting_router.router, dependencies=_admin_only)

# --- so o super admin: visao de todos os clientes + relatorio no WhatsApp ---
app.include_router(superadmin_router.router, dependencies=[Depends(auth.require_super)])

# --- publico: quem chama e a Evolution/Meta, autenticando pelo token da URL ou
# pela assinatura do payload ---
app.include_router(webhook_router.router)
# --- publico: callback do OAuth do Facebook, "Entrar com Facebook" e o webhook
# de Lead Ads (state assinado / assinatura do App Secret) ---
app.include_router(meta_router.public_router)
# --- publico: a tag do site e o coletor de eventos da jornada (/t/*) ---
app.include_router(collect_router.router)


@app.on_event("startup")
async def on_startup() -> None:
    await init_db()
    async with SessionLocal() as session:
        # base nova (ou vinda da versao sem login) precisa de alguem pra entrar
        await auth.ensure_bootstrap_user(session)
        # base anterior ao super admin: alguem precisa conseguir abrir a tela
        await auth.ensure_super_admin(session)
    async with SessionLocal() as session:
        # primeira subida em multi-numero: a config antiga vira o numero #1
        await numbers_service.seed_from_global_settings(session)
    async with SessionLocal() as session:
        # funil de atendimento: sinais de conversa da base que ja existia
        from app import funnel

        await funnel.backfill(session)
    async with SessionLocal() as session:
        # lead do formulario + conversa do WhatsApp que viraram dois contatos
        from app import dedupe

        await dedupe.merge_duplicates(session)
        # mesma conversa por telefone e por LID que viraram dois contatos
        await dedupe.merge_lid_duplicates(session)
    # fila de abordagem que sobrou de um restart volta a andar sozinha
    async with SessionLocal() as session:
        pending = (
            await session.execute(select(func.count(Outreach.id)).where(Outreach.status == "queued"))
        ).scalar_one()
    if pending:
        logging.getLogger(__name__).info("retomando %s abordagem(ns) na fila", pending)
        prospecting_router.start_queue_worker()
    # campanha de disparo que estava rodando no restart continua de onde parou
    from app import broadcasts

    await broadcasts.resume_pending()
    # estado das linhas por conta propria: sem isso a tela so descobre que uma
    # sessao caiu se um webhook chegar — e webhook nenhum chega justamente quando
    # ela cai. Guardado no app pra nao virar task orfa no shutdown.
    app.state.state_watcher = asyncio.create_task(state_watch.watch_states())
    # CRM e atribuicao sem depender do webhook: puxa conversa nova e acha o
    # anuncio na primeira mensagem, de tempos em tempos (veja app.auto_sync)
    app.state.auto_sync = asyncio.create_task(auto_sync.watch())
    # relatorio diario e alerta de linha caida no WhatsApp do super admin
    app.state.super_report = asyncio.create_task(superadmin.watch())
    # mensagens de follow-up programadas (app.followup)
    from app import followup

    app.state.followup = asyncio.create_task(followup.watch())


@app.on_event("shutdown")
async def on_shutdown() -> None:
    for name in ("state_watcher", "auto_sync", "super_report", "followup"):
        task = getattr(app.state, name, None)
        if task is not None:
            task.cancel()


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/api/stats", dependencies=_logged_in)
async def stats(number_id: int | None = Query(default=None)):
    """Numeros do topo da tela. Com `number_id`, so daquela linha."""

    from app import access

    def scoped(stmt, model):
        return access.scope(stmt, model.wa_number_id, number_id)

    async with SessionLocal() as session:
        total_contacts = (
            await session.execute(scoped(select(func.count(Contact.id)), Contact))
        ).scalar_one()
        attributed = (
            await session.execute(
                scoped(
                    select(func.count(Contact.id)).where(
                        (Contact.ctwa_clid.is_not(None))
                        | (Contact.gclid.is_not(None))
                        | (Contact.wbraid.is_not(None))
                        | (Contact.gbraid.is_not(None))
                    ),
                    Contact,
                )
            )
        ).scalar_one()

        conv_stmt = select(func.count(Conversion.id))
        dispatch_stmt = select(Dispatch.status, func.count()).group_by(Dispatch.status)
        if number_id is not None or access.is_restricted():
            conv_stmt = scoped(conv_stmt.join(Contact, Contact.id == Conversion.contact_id), Contact)
            dispatch_stmt = scoped(
                dispatch_stmt.join(Conversion, Conversion.id == Dispatch.conversion_id).join(
                    Contact, Contact.id == Conversion.contact_id
                ),
                Contact,
            )
        total_conversions = (await session.execute(conv_stmt)).scalar_one()
        by_status = dict((await session.execute(dispatch_stmt)).all())

        total_prospects = (
            await session.execute(scoped(select(func.count(Prospect.id)), Prospect))
        ).scalar_one()
        outreach_sent = (
            await session.execute(
                scoped(select(func.count(Outreach.id)).where(Outreach.status == "sent"), Outreach)
            )
        ).scalar_one()
        replied = (
            await session.execute(
                scoped(select(func.count(Prospect.id)).where(Prospect.replied_at.is_not(None)), Prospect)
            )
        ).scalar_one()
        numbers_count = len(
            [n for n in await numbers_service.list_numbers(session, channel="evolution") if access.can_see(n.id)]
        )
        rules_count = (await session.execute(select(func.count(KeywordRule.id)))).scalar_one()
        journeys = (
            await session.execute(
                scoped(select(func.count(func.distinct(TrackingEvent.transaction_id))), TrackingEvent)
            )
        ).scalar_one()
        wa_clicks = (
            await session.execute(
                scoped(
                    select(func.count(func.distinct(TrackingEvent.transaction_id))).where(
                        TrackingEvent.event_name == "click_whatsapp"
                    ),
                    TrackingEvent,
                )
            )
        ).scalar_one()
        journey_leads = (
            await session.execute(
                scoped(select(func.count(Contact.id)).where(Contact.transaction_id.is_not(None)), Contact)
            )
        ).scalar_one()
        rule_conversions = (
            await session.execute(
                scoped(
                    select(func.count(Conversion.id))
                    .join(Contact, Contact.id == Conversion.contact_id)
                    .where(Conversion.source == "rule"),
                    Contact,
                )
            )
        ).scalar_one()

    return {
        "contacts": total_contacts,
        "attributed_contacts": attributed,
        "conversions": total_conversions,
        "dispatches": by_status,
        "prospects": total_prospects,
        "outreach_sent": outreach_sent,
        "prospects_replied": replied,
        "numbers": numbers_count,
        "rules": rules_count,
        "rule_conversions": rule_conversions,
        "journeys": journeys,
        "whatsapp_clicks": wa_clicks,
        "journey_leads": journey_leads,
    }
