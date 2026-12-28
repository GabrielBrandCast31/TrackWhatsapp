"""Formularios de captacao (estilo Typeform), publicados em /f/{slug} no mesmo
dominio do painel e usados como destino das campanhas.

Cada formulario pertence a uma linha (o cliente). Uma resposta:

1. fica gravada em `form_responses`;
2. vira conversa no CRM dessa linha (nome, telefone e e-mail saem dos tipos das
   perguntas), com a jornada do site ligada pelo TL_ID quando a pagina tem a tag;
3. avisa a equipe no WhatsApp pela propria instancia da linha;
4. manda o Lead pro Meta (Pixel no navegador + Conversions API aqui, com o mesmo
   event_id para o Meta deduplicar);
5. faz POST num webhook, se configurado (com trava contra rede interna).

Os passos 3 a 5 correm depois de gravar: falha deles nunca perde o lead.

Enquanto a pessoa preenche, a pagina grava o rascunho em `form_partials` (uma
linha por visita). Quem fecha a aba no meio fica la como abandono; quem envia
tem o rascunho ligado a resposta e sai da lista.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import re
import secrets
import socket
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import funnel, journey, phones, settings_store
from app import qualification as ql
from app import sheets
from app import numbers as numbers_service
from app.db import SessionLocal
from app.ingest import upsert_contact
from app.models import Contact, FormPartial, FormResponse, LeadForm, WaNumber

log = logging.getLogger(__name__)

FIELD_TYPES = ("text", "email", "phone", "textarea", "number", "date", "url",
               "choice", "multi", "select", "rating", "info")
# "info" nao e pergunta: e uma tela de conteudo no meio da jornada (titulo, texto
# e midia) que prepara o lead antes da proxima pergunta. Nao gera resposta.
CONTENT_TYPE = "info"
OPTION_TYPES = ("choice", "multi", "select")
API_VERSION = os.getenv("META_API_VERSION", "v21.0")

# Aparencia padrao: a mesma paleta do painel (WhatsApp Web escuro)
DEFAULT_THEME = {
    "primary": "#25d366", "bg": "#0b141a", "text": "#e9edef", "button": "Enviar",
    "font": "sans", "radius": "xl", "gradient": True,
}
FONTS = ("sans", "serif", "mono")
RADII = ("none", "md", "xl", "full")

DEFAULT_SETTINGS = {
    "layout": "step",            # step = 1 pergunta por vez | page = tudo numa pagina
    "show_cover": True,
    "cover_button": "Começar",
    "show_progress": True,
    "show_branding": True,
    "branding_text": "Feito com 💚 pela Agência Brandcast",
    "logo_size": 44,
    "consent_enabled": False,
    "consent_text": "Autorizo o contato e o uso dos meus dados conforme a Política de Privacidade.",
    "redirect_url": "",
    "redirect_delay": 3,
    "webhook_url": "",
    # codigo de Test Events do Meta: com ele preenchido a CAPI manda o Lead como
    # teste (aparece em Eventos de teste e nao entra na otimizacao)
    "meta_test_event_code": "",
    # ao terminar, abre o WhatsApp da linha com a mensagem pronta (e o TL_ID da
    # jornada anexado — a conversa que chega ja cai ligada ao formulario)
    "whatsapp_redirect": False,
    "whatsapp_phone": "",        # vazio = o numero da propria linha
    "whatsapp_message": "Olá! Acabei de preencher o formulário e quero falar com vocês.",
    # junta as respostas do formulario na mensagem pronta do WhatsApp
    "whatsapp_include_answers": False,
    # primeiro atendimento: a linha manda sozinha uma mensagem pro lead logo
    # depois do envio — com ou sem redirecionamento (ver send_first_contact)
    "first_contact_enabled": False,
    "first_contact_message": "",     # vazio = FIRST_CONTACT_MESSAGE
    "first_contact_delay": 30,       # segundos; da tempo do lead mandar a msg pronta do wa.me
    "first_contact_audience": "all",  # all | qualified
    # carrega a tag de jornada da linha na pagina publica (TL_ID, UTMs, click ids)
    "track_journey": True,
    # Google Sheets via Apps Script (ver app/sheets.py): uma linha por resposta
    "sheets_enabled": False,
    "sheets_url": "",
    "sheets_tab": sheets.DEFAULT_TAB,
    "sheets_secret": "",             # confere no script; nunca vai pra pagina publica
    # usa o Pixel/Dataset e o token da CAPI da linha (aba Rastreamento) no lugar
    # dos campos proprios do formulario
    "use_line_pixel": False,
    # aviso de novo lead tambem para o numero da propria linha (alem do campo
    # `whatsapp_notify`): cai no "Voce" do WhatsApp do cliente
    "notify_line_number": False,
    # quiz: o mesmo formulario, com pontos por opcao e uma tela de resultado
    # (ver quiz_outcome). "form" = formulario comum.
    "kind": "form",
    "quiz_show_result": True,         # mostra o resultado na tela final
    "quiz_show_score": False,         # mostra os pontos junto do resultado
    "quiz_result_in_whatsapp": True,  # leva o resultado na mensagem pronta do WhatsApp
    "quiz_results": [],               # faixas de pontos -> resultado (clean_quiz_results)
}
LAYOUTS = ("step", "page")
KINDS = ("form", "quiz")
QUIZ_RESULTS_MAX = 12
QUIZ_POINTS_LIMIT = 1000
PUBLIC_SETTINGS = (
    "layout", "show_cover", "cover_button", "show_progress", "show_branding", "branding_text",
    "logo_size", "consent_enabled", "consent_text", "redirect_url", "redirect_delay",
    "whatsapp_redirect", "track_journey", "kind",
)
LOGO_MAX_CHARS = 400_000
FIRST_CONTACT_MESSAGE = (
    "Olá, {nome}! Recebemos o seu formulário. 😊\n"
    "Sou da equipe e vou te atender por aqui. Já estou olhando as suas respostas."
)
FIRST_CONTACT_AUDIENCES = ("all", "qualified")
FIRST_CONTACT_MAX_DELAY = 600
THANK_YOU = "Obrigado! Em breve entraremos em contato. 💚"


def slugify(title: str) -> str:
    base = (title or "form").lower()
    base = re.sub(r"[áàâã]", "a", base)
    base = re.sub(r"[éê]", "e", base)
    base = re.sub(r"[í]", "i", base)
    base = re.sub(r"[óôõ]", "o", base)
    base = re.sub(r"[ú]", "u", base)
    base = base.replace("ç", "c")
    s = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:40] or "form"
    return f"{s}-{secrets.token_hex(3)}"


def clean_fields(fields) -> list[dict]:
    out = []
    for i, f in enumerate(fields or []):
        if not isinstance(f, dict):
            continue
        ftype = f.get("type") if f.get("type") in FIELD_TYPES else "text"
        item = {
            "id": str(f.get("id") or f"q{i + 1}")[:40],
            "label": (str(f.get("label") or f"Pergunta {i + 1}")).strip()[:200],
            "type": ftype,
            "required": bool(f.get("required", True)),
            "placeholder": (str(f.get("placeholder") or "")).strip()[:120],
            "help": (str(f.get("help") or "")).strip()[:300],
            "options": [str(o).strip()[:100] for o in (f.get("options") or []) if str(o).strip()][:20]
            if ftype in OPTION_TYPES else [],
        }
        if item["options"]:
            # opcoes desqualificatorias: quem marca uma delas sai desqualificado na hora
            marked = {str(o).strip()[:100] for o in (f.get("disqualify") or []) if str(o).strip()}
            item["disqualify"] = [o for o in item["options"] if o in marked]
            # quiz: pontos e imagem por opcao (so as opcoes que existem)
            points = {}
            for o, v in (f.get("points") or {}).items() if isinstance(f.get("points"), dict) else ():
                o = str(o).strip()[:100]
                n = _quiz_number(v)
                if o in item["options"] and n:
                    points[o] = max(-QUIZ_POINTS_LIMIT, min(QUIZ_POINTS_LIMIT, n))
            if points:
                item["points"] = points
            images = {}
            for o, v in (f.get("images") or {}).items() if isinstance(f.get("images"), dict) else ():
                o, url = str(o).strip()[:100], str(v or "").strip()[:500]
                if o in item["options"] and url.startswith(("http://", "https://")):
                    images[o] = url
            if images:
                item["images"] = images
        if ftype == CONTENT_TYPE:
            media = str(f.get("media_url") or "").strip()[:500]
            item["required"] = False
            item["content"] = str(f.get("content") or "").strip()[:2000]
            item["media_url"] = media if media.startswith(("http://", "https://")) else ""
        out.append(item)
    # ids repetidos embaralhariam as respostas
    seen: set[str] = set()
    for i, f in enumerate(out):
        if f["id"] in seen:
            f["id"] = f"{f['id']}_{i}"
        seen.add(f["id"])
    return out[:30]


def question_fields(fields) -> list[dict]:
    """So o que o lead responde — sem as telas de conteudo."""
    return [f for f in clean_fields(fields) if f["type"] != CONTENT_TYPE]


async def meta_target(session: AsyncSession, form: LeadForm, number: WaNumber | None) -> tuple[str, str]:
    """(pixel_id, token da CAPI) deste formulario: os da linha (Rastreamento)
    quando `use_line_pixel` esta marcado, senao os campos do proprio formulario."""
    if clean_settings(form.settings)["use_line_pixel"]:
        cfg = numbers_service.effective_cfg(await settings_store.load(session), number)
        pixel = re.sub(r"\D", "", str(cfg.get("meta_dataset_id") or ""))[:32]
        return pixel, str(cfg.get("meta_capi_token") or "").strip()
    return form.pixel_id or "", form.capi_token or ""


def clean_theme(theme) -> dict:
    out = {**DEFAULT_THEME, **{k: v for k, v in (theme or {}).items() if k in DEFAULT_THEME}}
    for k in ("primary", "bg", "text"):
        v = str(out.get(k) or "").strip()
        out[k] = v if re.fullmatch(r"#[0-9a-fA-F]{6}", v) else DEFAULT_THEME[k]
    out["button"] = (str(out.get("button") or "").strip() or DEFAULT_THEME["button"])[:40]
    out["font"] = out["font"] if out["font"] in FONTS else DEFAULT_THEME["font"]
    out["radius"] = out["radius"] if out["radius"] in RADII else DEFAULT_THEME["radius"]
    out["gradient"] = bool(out["gradient"])
    return out


def clean_settings(settings) -> dict:
    settings = settings if isinstance(settings, dict) else {}
    out = dict(DEFAULT_SETTINGS)
    for k, v in settings.items():
        if k not in DEFAULT_SETTINGS:
            continue
        default = DEFAULT_SETTINGS[k]
        if isinstance(default, list):
            continue  # tratado a parte, abaixo
        if isinstance(default, bool):
            out[k] = bool(v)
        elif isinstance(default, int):
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                pass
        else:
            out[k] = str(v or "").strip()[:500]
    if out["layout"] not in LAYOUTS:
        out["layout"] = DEFAULT_SETTINGS["layout"]
    if out["kind"] not in KINDS:
        out["kind"] = DEFAULT_SETTINGS["kind"]
    out["quiz_results"] = clean_quiz_results(settings.get("quiz_results"))
    out["logo_size"] = max(20, min(out["logo_size"], 120))
    out["redirect_delay"] = max(0, min(out["redirect_delay"], 30))
    out["cover_button"] = out["cover_button"][:40] or DEFAULT_SETTINGS["cover_button"]
    out["branding_text"] = out["branding_text"][:120]
    out["whatsapp_phone"] = phones.digits(out["whatsapp_phone"])[:15]
    out["meta_test_event_code"] = re.sub(r"\s", "", out["meta_test_event_code"])[:64]
    for k in ("redirect_url", "webhook_url"):
        if out[k] and not out[k].startswith(("http://", "https://")):
            out[k] = ""
    if out["sheets_url"] and not sheets.valid_url(out["sheets_url"]):
        out["sheets_url"] = ""
    out["sheets_tab"] = out["sheets_tab"][:100] or sheets.DEFAULT_TAB
    if not re.fullmatch(r"[A-Za-z0-9_\-]{16,64}", out["sheets_secret"]):
        out["sheets_secret"] = ""
    # a mensagem pode ter varias linhas e passar dos 500 do resto dos textos
    out["first_contact_message"] = str(settings.get("first_contact_message") or "").strip()[:1500]
    out["first_contact_delay"] = max(0, min(out["first_contact_delay"], FIRST_CONTACT_MAX_DELAY))
    if out["first_contact_audience"] not in FIRST_CONTACT_AUDIENCES:
        out["first_contact_audience"] = DEFAULT_SETTINGS["first_contact_audience"]
    return out


def _quiz_number(v) -> float | None:
    """Pontos/limites de faixa: numero com ate 2 casas, ou None se vazio/invalido."""
    if v is None or isinstance(v, bool):
        return None
    try:
        n = round(float(str(v).strip().replace(",", ".")), 2)
    except ValueError:
        return None
    if n != n or n in (float("inf"), float("-inf")):
        return None
    return int(n) if n == int(n) else n


def clean_quiz_results(items) -> list[dict]:
    """Resultados do quiz: cada um vale para uma faixa de pontos [min, max]
    (limite vazio = aberto). Na hora de escolher vale o primeiro da lista que
    cobre a pontuacao — a ordem da tela e a prioridade."""
    out: list[dict] = []
    for i, r in enumerate(items if isinstance(items, list) else []):
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()[:120]
        if not title:
            continue
        image = str(r.get("image") or "").strip()[:500]
        lo, hi = _quiz_number(r.get("min")), _quiz_number(r.get("max"))
        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo
        rid = re.sub(r"[^A-Za-z0-9_-]", "", str(r.get("id") or ""))[:40] or f"r{i + 1}"
        out.append({
            "id": rid, "title": title,
            "text": str(r.get("text") or "").strip()[:1000],
            "image": image if image.startswith(("http://", "https://")) else "",
            "min": lo, "max": hi,
        })
    seen: set[str] = set()
    for i, r in enumerate(out):
        if r["id"] in seen:
            r["id"] = f"{r['id']}_{i}"
        seen.add(r["id"])
    return out[:QUIZ_RESULTS_MAX]


def quiz_score(fields: list[dict], answers: dict) -> float:
    """Soma dos pontos das opcoes marcadas (multipla escolha soma cada uma)."""
    total = 0.0
    for f in fields or []:
        points = f.get("points") or {}
        if not points:
            continue
        for opt in ql._selected(str((answers or {}).get(f["id"]) or ""), f):
            total += float(points.get(opt) or 0)
    total = round(total, 2)
    return int(total) if total == int(total) else total


def quiz_pick(results: list[dict], score: float) -> dict | None:
    for r in results or []:
        if (r["min"] is None or score >= r["min"]) and (r["max"] is None or score <= r["max"]):
            return r
    return None


def quiz_outcome(form: LeadForm, answers: dict) -> dict | None:
    """{score, result} do quiz para essas respostas; None se nao for quiz."""
    settings = clean_settings(form.settings)
    if settings["kind"] != "quiz":
        return None
    score = quiz_score(clean_fields(form.fields), answers)
    return {"score": score, "result": quiz_pick(settings["quiz_results"], score)}


def quiz_line(title: str | None, score) -> str:
    """"🏆 Resultado: Perfil X (12 pts)" — o que vai no aviso, no CRM e no WhatsApp."""
    if not title and score is None:
        return ""
    pts = "" if score is None else f"{score:g} pts" if isinstance(score, float) else f"{score} pts"
    if title:
        return f"🏆 Resultado: {title}" + (f" ({pts})" if pts else "")
    return f"🏆 Pontuação: {pts}"


def clean_logo(url) -> str:
    v = str(url or "").strip()
    if v.startswith("data:image/") and ";base64," in v:
        return v[:LOGO_MAX_CHARS]
    if v.startswith(("http://", "https://")):
        return v[:500]
    return ""


def apply(form: LeadForm, d: dict) -> None:
    """Aplica um patch vindo do painel, normalizando cada campo."""
    for k in ("title", "headline", "description", "thank_you", "whatsapp_notify"):
        if k in d and d[k] is not None:
            setattr(form, k, str(d[k]).strip()[: 200 if k == "title" else 2000])
    if "pixel_id" in d and d["pixel_id"] is not None:
        form.pixel_id = re.sub(r"\D", "", str(d["pixel_id"]))[:32]
    # o token nao volta pra tela: vazio mantem o atual, `capi_token_clear` apaga
    if str(d.get("capi_token") or "").strip():
        form.capi_token = str(d["capi_token"]).strip()[:400]
    if d.get("capi_token_clear"):
        form.capi_token = ""
    if "fields" in d:
        form.fields = clean_fields(d["fields"])
    if "theme" in d:
        form.theme = clean_theme(d["theme"])
    if "settings" in d:
        form.settings = clean_settings(d["settings"])
        if form.settings["sheets_enabled"] and not form.settings["sheets_secret"]:
            form.settings = {**form.settings, "sheets_secret": sheets.new_secret()}
    if "logo_url" in d:
        form.logo_url = clean_logo(d["logo_url"])
    if "qualification" in d:
        form.qualification = ql.clean_config(d["qualification"])
    for k in ("create_lead", "active"):
        if k in d and d[k] is not None:
            setattr(form, k, bool(d[k]))


# o que e do cliente (linha) e nao pode ir junto quando o formulario e clonado
# para OUTRA linha: Pixel/token proprios, numero do WhatsApp, aviso da equipe,
# planilha e webhook. Na mesma linha a copia leva tudo.
CLONE_RESET_SETTINGS = {
    "whatsapp_phone": "número do WhatsApp do redirecionamento (passa a ser o da nova linha)",
    "meta_test_event_code": "Test Event Code do Meta",
    "webhook_url": "webhook",
    "sheets_url": "planilha do Google Sheets",
}


def clone(form: LeadForm, number_id: int, created_by: int | None = None) -> tuple[LeadForm, list[str]]:
    """Copia do formulario para a linha `number_id`, pausada e com link novo.

    Devolve a copia e a lista (para a tela) do que ficou para configurar de novo.
    Respostas, visitas e incompletos nao vao: sao do formulario original.
    """
    other_line = number_id != form.wa_number_id
    settings = clean_settings(form.settings)
    reset: list[str] = []
    pixel_id, capi_token, notify = form.pixel_id or "", form.capi_token or "", form.whatsapp_notify or ""

    if other_line:
        for key, label in CLONE_RESET_SETTINGS.items():
            if settings[key]:
                reset.append(label)
                settings[key] = ""
        if settings["sheets_enabled"]:
            settings["sheets_enabled"] = False
        settings["sheets_secret"] = ""
        if pixel_id or capi_token:
            reset.append("Pixel e token próprios do formulário (a cópia usa os da nova linha)")
        if pixel_id or capi_token or settings["use_line_pixel"]:
            settings["use_line_pixel"] = True
        pixel_id = capi_token = ""
        if notify:
            reset.append("aviso da equipe no WhatsApp")
            notify = ""
    elif settings["sheets_secret"]:
        # segredo e por formulario: o script colado na planilha confere ele
        settings["sheets_secret"] = sheets.new_secret()

    title = (form.title or "Formulário").strip()
    copy = LeadForm(
        wa_number_id=number_id,
        slug=slugify(title),
        title=(title if other_line else f"{title} (cópia)")[:200],
        headline=form.headline or "",
        description=form.description or "",
        fields=clean_fields(form.fields),
        theme=clean_theme(form.theme),
        settings=settings,
        thank_you=form.thank_you or THANK_YOU,
        whatsapp_notify=notify,
        create_lead=bool(form.create_lead),
        active=False,
        pixel_id=pixel_id,
        capi_token=capi_token,
        logo_url=form.logo_url or "",
        qualification=dict(form.qualification or {}),
        created_by=created_by,
    )
    return copy, reset


def serialize(
    form: LeadForm, responses: int = 0, number: WaNumber | None = None, partials: int = 0, qualified: int = 0,
) -> dict:
    return {
        "id": form.id,
        "slug": form.slug,
        "wa_number_id": form.wa_number_id,
        "number_label": number.label if number else None,
        "title": form.title,
        "headline": form.headline or "",
        "description": form.description or "",
        "fields": clean_fields(form.fields),
        "theme": clean_theme(form.theme),
        "settings": clean_settings(form.settings),
        "thank_you": form.thank_you or THANK_YOU,
        "whatsapp_notify": form.whatsapp_notify or "",
        "create_lead": bool(form.create_lead),
        "active": bool(form.active),
        "views": form.views or 0,
        "responses": responses,
        "partials": partials,
        "pixel_id": form.pixel_id or "",
        # o token nunca volta inteiro: a tela so precisa saber que existe
        "capi_token": "",
        "capi_token__set": bool(form.capi_token),
        "logo_url": form.logo_url or "",
        "qualification": ql.clean_config(form.qualification),
        "qualified": qualified,
        "created_at": form.created_at,
    }


async def response_counts(session: AsyncSession, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = await session.execute(
        select(FormResponse.form_id, func.count(FormResponse.id))
        .where(FormResponse.form_id.in_(ids))
        .group_by(FormResponse.form_id)
    )
    return dict(rows.all())


async def qualified_counts(session: AsyncSession, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = await session.execute(
        select(FormResponse.form_id, func.count())
        .where(FormResponse.form_id.in_(ids), FormResponse.qualified.is_(True))
        .group_by(FormResponse.form_id)
    )
    return {fid: n for fid, n in rows.all()}


def serialize_response(r: FormResponse) -> dict:
    return {
        "id": r.id, "answers": r.answers or {}, "contact_id": r.contact_id,
        "transaction_id": r.transaction_id, "created_at": r.created_at,
        "qualified": r.qualified, "qualified_source": r.qualified_source,
        "qualification": r.qualification or {}, "qualified_at": r.qualified_at,
        "ql_event_status": r.ql_event_status, "ql_event_error": r.ql_event_error,
        "ql_event_at": r.ql_event_at,
        "sheets_status": r.sheets_status, "sheets_error": r.sheets_error,
        "quiz_score": r.quiz_score, "quiz_result": r.quiz_result,
    }


async def partial_counts(session: AsyncSession, ids: list[int]) -> dict[int, int]:
    """Preenchimentos abandonados (sem resposta enviada) por formulario."""
    if not ids:
        return {}
    rows = await session.execute(
        select(FormPartial.form_id, func.count(FormPartial.id))
        .where(FormPartial.form_id.in_(ids), FormPartial.response_id.is_(None))
        .group_by(FormPartial.form_id)
    )
    return dict(rows.all())


def line_phone(number: WaNumber | None) -> str:
    if number is None:
        return ""
    return phones.digits(number.display_phone_number or "") or phones.digits(
        (number.evo_owner_jid or "").split("@")[0].split(":")[0]
    )


def public_payload(form: LeadForm, number: WaNumber | None, pixel_id: str | None = None) -> dict:
    settings = clean_settings(form.settings)
    wa_phone = settings["whatsapp_phone"] or line_phone(number)
    out = {
        "slug": form.slug,
        "headline": form.headline or form.title,
        "description": form.description or "",
        # sem as opcoes desqualificatorias: o lead nao precisa saber qual resposta barra
        # nem os pontos do quiz: o resultado e calculado no servidor
        "fields": [{k: v for k, v in f.items() if k not in ("disqualify", "points")} for f in clean_fields(form.fields)],
        "theme": clean_theme(form.theme),
        "thank_you": form.thank_you or THANK_YOU,
        "pixel_id": (form.pixel_id or "") if pixel_id is None else pixel_id,
        "logo_url": form.logo_url or "",
        "settings": {k: v for k, v in settings.items() if k in PUBLIC_SETTINGS},
        # so o que a pagina precisa: a chave publica da tag e o destino do WhatsApp
        "site_key": number.site_key if (number and settings["track_journey"]) else None,
        "whatsapp": {"phone": wa_phone, "message": settings["whatsapp_message"]}
        if settings["whatsapp_redirect"] and wa_phone else None,
    }
    return out


# ---------------------------------------------------------------------------
# envio
# ---------------------------------------------------------------------------

class SubmitError(ValueError):
    pass


def normalize_answers(form: LeadForm, answers: dict) -> tuple[dict, dict]:
    clean: dict[str, str] = {}
    labels: dict[str, str] = {}
    for f in question_fields(form.fields):
        raw = answers.get(f["id"], "")
        if isinstance(raw, (list, tuple)):
            allowed = set(f["options"])
            v = ", ".join(str(x).strip() for x in raw if str(x).strip() and (not allowed or str(x).strip() in allowed))[:1000]
        else:
            v = str(raw or "").strip()[:1000]
        if f["required"] and not v:
            raise SubmitError(f'O campo "{f["label"]}" é obrigatório.')
        if v and f["type"] == "email" and not re.fullmatch(r"\S+@\S+\.\S+", v):
            raise SubmitError(f'"{f["label"]}": e-mail inválido.')
        if v and f["type"] == "phone" and len(phones.digits(v)) < 10:
            raise SubmitError(f'"{f["label"]}": digite o telefone com DDD.')
        if v and f["type"] in ("choice", "select") and f["options"] and v not in f["options"]:
            raise SubmitError(f'"{f["label"]}": escolha uma das opções.')
        clean[f["id"]] = v
        labels[f["id"]] = f["label"]
    return clean, labels


SESSION_KEY_SHAPE = re.compile(r"[A-Za-z0-9_-]{8,64}")


def partial_answers(form: LeadForm, answers: dict) -> dict:
    """Respostas do jeito que estao, sem validar: o rascunho pode estar no meio."""
    out: dict[str, str] = {}
    for f in question_fields(form.fields):
        raw = answers.get(f["id"], "")
        if isinstance(raw, (list, tuple)):
            v = ", ".join(str(x).strip() for x in raw if str(x).strip())
        else:
            v = str(raw or "").strip()
        if v:
            out[f["id"]] = v[:1000]
    return out


async def save_partial(session: AsyncSession, form: LeadForm, sid: str, answers: dict, step: int, ctx: dict) -> bool:
    """Grava (ou atualiza) o preenchimento em andamento dessa visita.

    Visita sem nenhuma resposta nao vira linha, e uma visita que ja enviou nao
    volta a ser rascunho (o navegador pode mandar o ultimo salvamento atrasado).
    """
    if not SESSION_KEY_SHAPE.fullmatch(sid or ""):
        return False
    clean = partial_answers(form, answers)
    partial = (
        await session.execute(
            select(FormPartial).where(FormPartial.form_id == form.id, FormPartial.session_key == sid)
        )
    ).scalars().first()
    if partial is not None and partial.response_id is not None:
        return False
    if not clean:
        return False
    if partial is None:
        partial = FormPartial(form_id=form.id, session_key=sid)
        session.add(partial)
    partial.answers = clean
    partial.step = max(0, min(int(step or 0), len(clean_fields(form.fields))))
    tl = ctx.get("tl")
    if tl and journey.TL_ID_SHAPE.match(tl):
        partial.transaction_id = tl
    partial.ip = (ctx.get("ip") or "")[:64] or None
    partial.user_agent = (ctx.get("ua") or "")[:500] or None
    try:
        await session.commit()
    except IntegrityError:
        # dois salvamentos da mesma visita ao mesmo tempo: o outro ja gravou
        await session.rollback()
        return False
    return True


def _first(form: LeadForm, clean: dict, ftype: str) -> str:
    for f in clean_fields(form.fields):
        if f["type"] == ftype and clean.get(f["id"]):
            return clean[f["id"]]
    return ""


def lead_identity(form: LeadForm, clean: dict) -> tuple[str, str, str]:
    """(nome, telefone, e-mail) pelos tipos das perguntas."""
    return _first(form, clean, "text"), _first(form, clean, "phone"), _first(form, clean, "email")


async def submit(session: AsyncSession, form: LeadForm, answers: dict, ctx: dict) -> dict:
    settings = clean_settings(form.settings)
    if settings["consent_enabled"] and not ctx.get("consent"):
        raise SubmitError("É preciso aceitar o termo de consentimento para enviar.")
    clean, labels = normalize_answers(form, answers)
    nome, phone, email = lead_identity(form, clean)
    resumo = "\n".join(f"{labels[k]}: {v}" for k, v in clean.items() if v)

    tl = ctx.get("tl") if journey.TL_ID_SHAPE.match(str(ctx.get("tl") or "")) else None
    number = await session.get(WaNumber, form.wa_number_id) if form.wa_number_id else None
    now = datetime.now(timezone.utc)

    qcfg = ql.clean_config(form.qualification)
    verdict = ql.evaluate(qcfg, clean_fields(form.fields), clean)
    response = FormResponse(
        form_id=form.id, answers=clean, transaction_id=tl,
        ip=(ctx.get("ip") or "")[:64] or None, user_agent=(ctx.get("ua") or "")[:500] or None,
        capi_ctx={k: ctx.get(k) or "" for k in ("fbp", "fbc", "url", "event_id")},
    )
    if verdict["qualified"] is not None:
        _apply_verdict(response, verdict, now)
    quiz = quiz_outcome(form, clean)
    if quiz is not None:
        response.quiz_score = quiz["score"]
        response.quiz_result = quiz["result"]["title"] if quiz["result"] else None
        resumo = f"{quiz_line(response.quiz_result, quiz['score'])}\n{resumo}"
    session.add(response)

    # o envio do formulario e um evento da jornada do visitante
    if tl and number is not None:
        event = journey.build_event(
            number,
            {
                "tl": tl, "event_name": "form_submit", "event_id": ctx.get("event_id"),
                "page_url": ctx.get("url"), "props": {"form": form.slug, "title": form.title},
                "click_ids": {"fbp": ctx.get("fbp"), "fbc": ctx.get("fbc")},
            },
            ctx.get("ip"), ctx.get("ua"),
        )
        if event is not None:
            session.add(event)
    await session.flush()

    # o rascunho dessa visita deixa de ser abandono: virou resposta. Sem rascunho
    # ainda, cria ja fechado — um salvamento atrasado nao reabre como abandono.
    sid = ctx.get("sid") or ""
    if SESSION_KEY_SHAPE.fullmatch(sid):
        partial = (
            await session.execute(
                select(FormPartial).where(FormPartial.form_id == form.id, FormPartial.session_key == sid)
            )
        ).scalars().first()
        if partial is None:
            partial = FormPartial(form_id=form.id, session_key=sid, step=len(clean_fields(form.fields)))
            session.add(partial)
        partial.answers = {k: v for k, v in clean.items() if v}
        partial.response_id = response.id

    contact = None
    e164 = phones.to_e164(phone) if phone else None
    wa_id = phones.to_wa_id(e164) if e164 else None
    if form.create_lead and number is not None and wa_id:
        contact, created = await upsert_contact(
            session, wa_id, nome or None, {}, numbers_service.evo_routing_key(number.evo_instance or ""),
            number.id, keep_wa_id=True,
        )
        if created or contact.origin in ("webhook", "sync"):
            # quem ja conversava e depois preencheu tambem passa a ser lead do formulario
            contact.origin = "form"
        await session.flush()
        if nome and not contact.name:
            contact.name = nome
        header = f"📝 Formulário “{form.title}” — {now.astimezone().strftime('%d/%m %H:%M')}"
        contact.note = f"{header}\n{resumo}" + (f"\n\n{contact.note}" if contact.note else "")
        if not contact.first_message:
            contact.first_message = f"[formulário] {form.title}"
        if contact.last_message_at is None:
            contact.last_message_at = now
            contact.last_message_body = f"📝 Respondeu o formulário “{form.title}”"
        if tl:
            await journey.attach_journey(session, contact, f"tl={tl}", now, is_new=created)
        response.contact_id = contact.id
        if response.qualified and qcfg["move_to_mql"]:
            funnel.advance(contact, "mql", "form", now)

    await session.commit()

    # avisos depois do commit: o lead ja esta salvo, aviso lento nao segura a tela
    schedule(_after_submit(form.id, response.id, clean, labels, nome, phone, email, ctx))

    # o navegador dispara o mesmo evento no Pixel, com o mesmo event_id (o Meta deduplica)
    qualified_event = None
    pixel_id, _ = await meta_target(session, form, number)
    if response.qualified and qcfg["send_event"] and pixel_id:
        qualified_event = {
            "name": qcfg["event_name"],
            "event_id": qualified_event_id(response.id),
            "standard": qcfg["event_name"] in ql.STANDARD_EVENTS,
        }

    # lead barrado: nao vai pro WhatsApp nem pro redirecionamento padrao (que pode
    # ser um wa.me) — fica na tela final dele, com destino proprio se houver
    blocked = whatsapp_blocked(qcfg, response.qualified, response.qualification)
    whatsapp = None
    if settings["whatsapp_redirect"] and not blocked:
        target = settings["whatsapp_phone"] or line_phone(number)
        if target:
            msg = settings["whatsapp_message"]
            if quiz is not None:
                title = quiz["result"]["title"] if quiz["result"] else ""
                if "{resultado}" in msg or "{pontos}" in msg:
                    msg = msg.replace("{resultado}", title).replace("{pontos}", f"{quiz['score']:g}")
                elif settings["quiz_result_in_whatsapp"] and title:
                    msg = f"{msg}\n\n*Meu resultado:* {title}" if msg.strip() else f"*Meu resultado:* {title}"
            if settings["whatsapp_include_answers"]:
                msg = with_answers(msg, clean, labels)
            if tl:
                msg = f"{msg}\n\ntl={tl}"
            whatsapp = f"https://wa.me/{target}?text={quote(msg)}"
    return {
        "ok": True,
        "id": response.id,
        "thank_you": (blocked and qcfg["unqualified_message"]) or form.thank_you or THANK_YOU,
        "redirect_url": qcfg["unqualified_redirect_url"] if blocked else (whatsapp or settings["redirect_url"]),
        "redirect_delay": qcfg["unqualified_redirect_delay"] if blocked else settings["redirect_delay"],
        "qualified_event": qualified_event,
        "quiz": _public_quiz(quiz, settings),
    }


def _public_quiz(quiz: dict | None, settings: dict) -> dict | None:
    """O que a tela final do quiz mostra (nada, se o resultado estiver escondido)."""
    if quiz is None or not settings["quiz_show_result"]:
        return None
    r = quiz["result"]
    if r is None and not settings["quiz_show_score"]:
        return None
    return {
        "title": r["title"] if r else "", "text": r["text"] if r else "", "image": r["image"] if r else "",
        "score": quiz["score"] if settings["quiz_show_score"] else None,
    }


ANSWERS_MAX_CHARS = 1500


def with_answers(message: str, clean: dict, labels: dict) -> str:
    """Mensagem pronta do WhatsApp + as respostas do lead ("*Pergunta:* resposta")."""
    lines = []
    for k, v in clean.items():
        if not v:
            continue
        value = ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
        lines.append(f"*{labels.get(k) or k}:* {value.strip()}")
    block = "\n".join(lines)
    if len(block) > ANSWERS_MAX_CHARS:
        block = block[: ANSWERS_MAX_CHARS - 1].rstrip() + "…"
    if not block:
        return message
    return f"{message}\n\n{block}" if message.strip() else block


def whatsapp_blocked(qcfg: dict, qualified: bool | None, verdict: dict | None = None) -> bool:
    """O lead nao vai pro WhatsApp da linha: marcou uma opcao desqualificatoria
    (sempre barra), ou o formulario so deixa o qualificado ir e este nao
    qualificou. Sem classificacao (None) ninguem e barrado."""
    if qualified is False and (verdict or {}).get("disqualified_by"):
        return True
    return bool(qcfg["enabled"] and qcfg["whatsapp_only_qualified"] and qualified is False)


# referencia forte das tasks de pos-envio: sem ela o GC pode recolher no meio
_tasks: set[asyncio.Task] = set()


def qualified_event_id(response_id: int) -> str:
    """Fixo por resposta: Pixel e CAPI deduplicam, e a classificacao manual
    depois nao conta o mesmo lead duas vezes."""
    return f"ql-{response_id}"


async def _after_submit(form_id, response_id, clean, labels, nome, phone, email, ctx) -> None:
    async with SessionLocal() as session:
        form = await session.get(LeadForm, form_id)
        if form is None:
            return
        number = await session.get(WaNumber, form.wa_number_id) if form.wa_number_id else None
        resumo = "\n".join(f"{labels[k]}: {v}" for k, v in clean.items() if v)

        if number is not None and number.channel == "evolution":
            try:
                await fix_wa_id(session, number, response_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("formulario %s: conferir o numero no WhatsApp falhou: %s", form.id, exc)

        response = await session.get(FormResponse, response_id)
        if response is not None and response.quiz_score is not None:
            resumo = f"{quiz_line(response.quiz_result, response.quiz_score)}\n{resumo}"
        qcfg = ql.clean_config(form.qualification)
        qualified = response.qualified if response is not None else None
        verdict = response.qualification if response is not None else None
        blocked = whatsapp_blocked(qcfg, qualified, verdict)
        disq = ql.disqualified_text(clean_fields(form.fields), verdict, clean)
        skip_notify = qcfg["notify_only_qualified"] and qualified is False and (qcfg["enabled"] or bool(disq))
        targets = notify_targets(form.whatsapp_notify, clean_settings(form.settings)["notify_line_number"], number)
        if targets and number is not None and not skip_notify:
            text = notify_text(form.title, resumo, qualified=qualified, blocked=blocked, disqualified=disq)
            for target in targets:
                try:
                    await send_notify(session, number, target, text)
                except Exception as exc:  # noqa: BLE001
                    log.warning("formulario %s: aviso no WhatsApp (%s) falhou: %s", form.id, target[-4:], exc)

        # lead barrado: so uma confirmacao de que o formulario chegou, se ligada
        if blocked and qcfg["notify_lead_unqualified"] and number is not None and phone:
            contact = await session.get(Contact, response.contact_id) if response.contact_id else None
            to = contact.wa_id if contact is not None and (contact.wa_id or "").isdigit() else phone
            try:
                await send_notify(session, number, to, ql.lead_message(qcfg["unqualified_lead_message"], nome))
            except Exception as exc:  # noqa: BLE001
                log.warning("formulario %s: confirmação ao lead não qualificado falhou: %s", form.id, exc)

        settings = clean_settings(form.settings)
        # quem ja recebeu a confirmacao de nao qualificado nao ganha uma segunda mensagem
        got_unqualified_msg = blocked and qcfg["notify_lead_unqualified"]
        # desqualificado nunca recebe o primeiro atendimento, seja qual for o publico
        if (number is not None and phone and response is not None and not got_unqualified_msg
                and not is_disqualified(response) and first_contact_applies(settings, qualified)):
            schedule(send_first_contact(form.id, response.id, phone, nome, settings["first_contact_delay"]))

        pixel_id, capi_token = await meta_target(session, form, number)
        if pixel_id and capi_token:
            try:
                await send_capi_lead(form, nome, email, phone, ctx, target=(pixel_id, capi_token))
            except Exception as exc:  # noqa: BLE001
                log.warning("formulario %s: CAPI falhou: %s", form.id, exc)

        if response is not None and response.qualified:
            try:
                await send_qualified_event(session, form, response)
            except Exception as exc:  # noqa: BLE001
                log.warning("formulario %s: evento de lead qualificado falhou: %s", form.id, exc)

        if response is not None and sheets_ready(form):
            await push_to_sheets(session, form, response)

        url = clean_settings(form.settings)["webhook_url"]
        if url:
            try:
                quiz = ({"score": response.quiz_score, "result": response.quiz_result}
                        if response is not None and response.quiz_score is not None else None)
                await send_webhook(form, response_id, clean, labels, url, qualified, quiz)
            except Exception as exc:  # noqa: BLE001
                log.warning("formulario %s: webhook falhou: %s", form.id, exc)


def schedule(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def is_disqualified(response: FormResponse) -> bool:
    """Marcou opcao desqualificatoria e segue nao qualificado (a equipe pode ter
    corrigido na mao depois)."""
    return response.qualified is False and bool((response.qualification or {}).get("disqualified_by"))


def first_contact_applies(settings: dict, qualified: bool | None) -> bool:
    """Primeiro atendimento ligado e o lead esta no publico escolhido. Sem
    classificacao (None) o publico "so qualificados" nao barra ninguem."""
    if not settings["first_contact_enabled"]:
        return False
    return not (settings["first_contact_audience"] == "qualified" and qualified is False)


def first_contact_text(template: str, nome: str, title: str) -> str:
    """{nome} = primeiro nome (sem nome, some o vocativo), {nome_completo} e {formulario}."""
    text = (template or "").strip() or FIRST_CONTACT_MESSAGE
    text = text.replace("{formulario}", title or "").replace("{nome_completo}", (nome or "").strip())
    return ql.lead_message(text, nome)


async def send_first_contact(form_id: int, response_id: int, phone: str, nome: str, delay: int) -> None:
    """Mensagem de primeiro atendimento pro lead, pela instancia da linha.

    Espera `delay` segundos antes: quem foi levado ao WhatsApp manda a mensagem
    pronta primeiro e a resposta da linha chega depois, na ordem natural da
    conversa. Usa o numero ja conferido no WhatsApp (fix_wa_id) quando ha
    contato. A espera vive na memoria: um restart do servidor nesse meio perde o envio.
    """
    if delay:
        await asyncio.sleep(delay)
    async with SessionLocal() as session:
        form = await session.get(LeadForm, form_id)
        response = await session.get(FormResponse, response_id)
        if form is None or response is None or not form.wa_number_id or is_disqualified(response):
            return
        number = await session.get(WaNumber, form.wa_number_id)
        if number is None:
            return
        contact = await session.get(Contact, response.contact_id) if response.contact_id else None
        to = contact.wa_id if contact is not None and (contact.wa_id or "").isdigit() else phone
        settings = clean_settings(form.settings)
        try:
            await send_notify(session, number, to, first_contact_text(settings["first_contact_message"], nome, form.title))
        except Exception as exc:  # noqa: BLE001
            log.warning("formulario %s: primeiro atendimento falhou: %s", form.id, exc)
            return
        log.info("formulario %s: primeiro atendimento enviado (resposta %s)", form.id, response_id)


def notify_text(
    title: str, resumo: str, test: bool = False, qualified: bool | None = None, blocked: bool = False,
    disqualified: str = "",
) -> str:
    if test:
        return f"🧪 *Teste de aviso — formulário \"{title}\"*\n\nAssim chega o aviso de cada nova resposta:\n\n{resumo}"
    tag = {True: "\n✅ *Lead qualificado*", False: "\n⚪ Não qualificado pelos critérios"}.get(qualified, "")
    if disqualified and qualified is False:
        tag = f"\n⛔ *Desqualificado* — {disqualified}"
    if blocked:
        tag += "\n🚫 Não foi levado ao WhatsApp da linha"
    return f"🔥 *Novo lead no formulário \"{title}\"!*{tag}\n\n{resumo}"


def notify_targets(notify_phone: str | None, to_line: bool, number: WaNumber | None) -> list[str]:
    """Numeros que recebem o aviso de novo lead: o digitado e/ou o da propria linha.

    O mesmo numero nos dois nao recebe o aviso duas vezes. Linha sem numero
    conhecido (ainda nao conectada) fica de fora.
    """
    out: list[str] = []
    seen: set[str] = set()
    candidates = [notify_phone or ""] + ([line_phone(number)] if to_line else [])
    for raw in candidates:
        digits = phones.digits(raw)
        if len(digits) < 10:
            continue
        key = phones.to_wa_id(phones.to_e164(digits)) or digits
        if key not in seen:
            seen.add(key)
            out.append(digits)
    return out


async def send_notify(session: AsyncSession, number: WaNumber, phone: str, text: str) -> None:
    """Aviso da equipe no WhatsApp, pela instancia da propria linha."""
    from app.services import evolution

    cfg = numbers_service.effective_cfg(await settings_store.load(session), number)
    to = phones.to_wa_id(phones.to_e164(phone)) or phones.digits(phone)
    await evolution.send_text(cfg, to, text)


SAMPLE_ANSWERS = {
    "text": "Maria Silva", "email": "maria@exemplo.com", "phone": "(31) 98888-7777",
    "number": "3", "date": "01/12/2026", "url": "https://exemplo.com", "rating": "5",
    "textarea": "Gostaria de saber mais.",
}


def sample_resumo(fields) -> str:
    """Resumo com respostas de exemplo, no mesmo formato do aviso real."""
    lines = []
    for f in question_fields(fields):
        v = f["options"][0] if f["options"] else SAMPLE_ANSWERS.get(f["type"], "Resposta de exemplo")
        lines.append(f"{f['label']}: {v}")
    return "\n".join(lines) or "Seu nome: Maria Silva"


async def fix_wa_id(session: AsyncSession, number: WaNumber, response_id: int) -> None:
    """Troca o telefone digitado pelo id que o WhatsApp usa (com ou sem o nono
    digito — so a Evolution sabe). Assim o card do formulario ja nasce com o
    numero da conversa, e se a conversa ja existe, os dois viram um so.
    """
    from app import dedupe
    from app.services import evolution

    response = await session.get(FormResponse, response_id)
    contact = await session.get(Contact, response.contact_id) if response and response.contact_id else None
    if contact is None or not contact.phone_e164:
        return
    cfg = numbers_service.effective_cfg(await settings_store.load(session), number)
    wa_id = await evolution.whatsapp_id(cfg, contact.wa_id)
    if not wa_id or wa_id == contact.wa_id:
        return
    existing = (
        await session.execute(
            select(Contact)
            .where(Contact.wa_id == wa_id, Contact.id != contact.id)
            .where(Contact.wa_number_id.is_(None) | (Contact.wa_number_id == contact.wa_number_id))
            .order_by(Contact.wa_number_id.is_(None), Contact.id)
        )
    ).scalars().first()
    if existing is not None:
        # a pessoa ja conversava: a conversa fica, e herda o formulario
        await dedupe.absorb(session, existing, contact)
    else:
        log.info("formulario: contato %s %s -> %s (id do WhatsApp)", contact.id, contact.wa_id, wa_id)
        contact.wa_id = wa_id
        contact.phone_e164 = phones.to_e164(wa_id)
    await session.commit()


# ---------------------------------------------------------------------------
# Meta Conversions API (Lead, action_source=website)
# ---------------------------------------------------------------------------

def _h(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def capi_user_data(nome: str, email: str, phone: str, ctx: dict) -> dict:
    data: dict = {}
    if email:
        data["em"] = [_h(email.strip().lower())]
    digits = phones.digits(phones.to_e164(phone) or phone) if phone else ""
    if digits:
        data["ph"] = [_h(digits)]
    first = (nome or "").strip().split(" ")[0].lower()
    if first:
        data["fn"] = [_h(first)]
    if ctx.get("ip"):
        data["client_ip_address"] = ctx["ip"]
    if ctx.get("ua"):
        data["client_user_agent"] = ctx["ua"]
    for k in ("fbp", "fbc"):
        if ctx.get(k):
            data[k] = ctx[k]
    return data


async def send_capi_lead(
    form: LeadForm, nome: str, email: str, phone: str, ctx: dict, target: tuple[str, str] | None = None,
) -> None:
    await send_capi_event(form, "Lead", ctx.get("event_id") or secrets.token_hex(16),
                          nome, email, phone, ctx, {"content_name": form.title}, target=target)


async def send_capi_event(
    form: LeadForm, event_name: str, event_id: str, nome: str, email: str, phone: str, ctx: dict,
    custom_data: dict | None = None, target: tuple[str, str] | None = None,
) -> None:
    """`target` = (pixel_id, token) ja resolvido por `meta_target`; sem ele, os do formulario."""
    pixel_id, token = target or (form.pixel_id, form.capi_token)
    payload = {
        "data": [{
            "event_name": event_name,
            "event_time": int(time.time()),
            "action_source": "website",
            "event_id": event_id,
            "event_source_url": ctx.get("url") or "",
            "user_data": capi_user_data(nome, email, phone, ctx),
            "custom_data": custom_data or {},
        }],
        # token no corpo, nao na URL (URL com credencial vaza em log)
        "access_token": token,
    }
    test_code = clean_settings(form.settings)["meta_test_event_code"]
    if test_code:
        payload["test_event_code"] = test_code
    url = f"https://graph.facebook.com/{API_VERSION}/{pixel_id}/events"
    async with httpx.AsyncClient(timeout=8) as client:
        r = await client.post(url, json=payload)
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code} {r.text[:300]}")


async def send_qualified_event(session: AsyncSession, form: LeadForm, response: FormResponse) -> str:
    """Manda o evento de lead qualificado (QualifiedLead por padrao) pela CAPI.

    Uma vez por resposta: se ja saiu, nao repete (reclassificar nao duplica).
    Grava o resultado na resposta para a tela mostrar. Devolve o status.
    """
    qcfg = ql.clean_config(form.qualification)
    if not qcfg["send_event"] or response.ql_event_status == "sent":
        return response.ql_event_status or "off"
    now = datetime.now(timezone.utc)
    number = await session.get(WaNumber, form.wa_number_id) if form.wa_number_id else None
    target = await meta_target(session, form, number)
    if not all(target):
        response.ql_event_status, response.ql_event_error = "skipped", "Formulário sem Pixel e token da CAPI."
        response.ql_event_at = now
        await session.commit()
        return "skipped"
    nome, phone, email = lead_identity(form, response.answers or {})
    ctx = {**(response.capi_ctx or {}), "ip": response.ip or "", "ua": response.user_agent or ""}
    custom = {
        "content_name": form.title,
        "lead_score": (response.qualification or {}).get("score", 0),
        "qualification_source": response.qualified_source or "auto",
    }
    try:
        await send_capi_event(form, qcfg["event_name"], qualified_event_id(response.id),
                              nome, email, phone, ctx, custom, target=target)
        response.ql_event_status, response.ql_event_error = "sent", None
    except Exception as exc:  # noqa: BLE001
        log.warning("formulario %s: evento %s falhou: %s", form.id, qcfg["event_name"], exc)
        response.ql_event_status, response.ql_event_error = "failed", str(exc)[:500]
    response.ql_event_at = now
    await session.commit()
    return response.ql_event_status


def _apply_verdict(response: FormResponse, verdict: dict, now: datetime) -> None:
    response.qualified = verdict["qualified"]
    response.qualified_source = "auto" if verdict["qualified"] is not None else None
    response.qualification = {k: verdict[k] for k in ("score", "matched", "failed", "disqualified_by")}
    response.qualified_at = now


async def set_manual_qualification(session: AsyncSession, form: LeadForm, response: FormResponse,
                                   qualified: bool | None) -> None:
    """Classificacao feita pela equipe. None volta para a avaliacao automatica.

    Qualificou (na mao ou de volta no automatico): move para MQL se configurado
    e manda o evento, se ainda nao saiu para essa resposta.
    """
    qcfg = ql.clean_config(form.qualification)
    now = datetime.now(timezone.utc)
    if qualified is None:
        _apply_verdict(response, ql.evaluate(qcfg, clean_fields(form.fields), response.answers or {}), now)
    else:
        response.qualified = qualified
        response.qualified_source = "manual"
        response.qualified_at = now
    if response.qualified and qcfg["move_to_mql"] and response.contact_id:
        contact = await session.get(Contact, response.contact_id)
        if contact is not None:
            funnel.advance(contact, "mql", "form", now)
    await session.commit()
    if response.qualified:
        await send_qualified_event(session, form, response)


async def reapply_qualification(session: AsyncSession, form: LeadForm) -> dict:
    """Reavalia as respostas automaticas com os criterios atuais. Nao mexe nas
    manuais e nao dispara evento (lead antigo nao deve virar conversao de hoje)."""
    qcfg = ql.clean_config(form.qualification)
    fields = clean_fields(form.fields)
    rows = (
        await session.execute(
            select(FormResponse).where(
                FormResponse.form_id == form.id,
                FormResponse.qualified_source.is_(None) | (FormResponse.qualified_source != "manual"),
            )
        )
    ).scalars().all()
    changed = 0
    now = datetime.now(timezone.utc)
    for r in rows:
        verdict = ql.evaluate(qcfg, fields, r.answers or {})
        if verdict["qualified"] != r.qualified:
            changed += 1
        _apply_verdict(r, verdict, now)
    await session.commit()
    return {"evaluated": len(rows), "changed": changed}


def sheets_ready(form: LeadForm) -> bool:
    cfg = clean_settings(form.settings)
    return bool(cfg["sheets_enabled"] and cfg["sheets_url"] and cfg["sheets_secret"])


async def push_to_sheets(session: AsyncSession, form: LeadForm, response: FormResponse) -> str:
    """Acrescenta a resposta na planilha e grava o resultado na resposta."""
    cfg = clean_settings(form.settings)
    contact = await session.get(Contact, response.contact_id) if response.contact_id else None
    columns = sheets.build_columns(
        form_title=form.title, response_id=response.id, created_at=response.created_at,
        fields=question_fields(form.fields), answers=response.answers or {}, qualified=response.qualified,
        contact_utm=(contact.last_utm or contact.first_utm) if contact else None,
        page_url=(response.capi_ctx or {}).get("url") or "", transaction_id=response.transaction_id,
        quiz=(response.quiz_score, response.quiz_result) if cfg["kind"] == "quiz" else None,
    )
    try:
        await sheets.append_row(cfg["sheets_url"], cfg["sheets_secret"], cfg["sheets_tab"], columns)
        response.sheets_status, response.sheets_error = "sent", None
    except Exception as exc:  # noqa: BLE001
        log.warning("formulario %s: planilha falhou: %s", form.id, exc)
        response.sheets_status, response.sheets_error = "failed", str(exc)[:500]
    await session.commit()
    return response.sheets_status


# ---------------------------------------------------------------------------
# webhook (com trava contra rede interna)
# ---------------------------------------------------------------------------

WEBHOOK_ALLOW_HOSTS = {
    h.strip().lower() for h in os.getenv("FORM_WEBHOOK_ALLOW_HOSTS", "").split(",") if h.strip()
}


def check_webhook_target(url: str) -> str | None:
    """Resolve o host UMA vez e recusa IP privado/loopback/link-local (SSRF).

    Devolve o IP validado — a conexao vai direto nele. Resolver de novo na hora de
    conectar abriria brecha pra DNS rebinding (o nome responde um IP publico na
    checagem e um interno logo depois). None = host liberado em
    FORM_WEBHOOK_ALLOW_HOSTS, que conecta pelo nome normalmente.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("o webhook precisa usar http ou https")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError("o webhook está sem host")
    if host in WEBHOOK_ALLOW_HOSTS:
        return None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"o host do webhook não resolve ({exc})") from exc
    ips = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"webhook aponta para endereço interno ({ip}) — bloqueado")
        ips.append(ip)
    if not ips:
        raise ValueError("o host do webhook não resolve")
    return str(ips[0])


def pinned_request(url: str, ip: str | None) -> tuple[str, dict, dict]:
    """(url, headers, extensions) conectando no IP validado.

    O Host vai no header e, em HTTPS, o nome vai como SNI — o certificado continua
    sendo conferido contra o nome do site, nao contra o IP.
    """
    if ip is None:
        return url, {}, {}
    parts = urlsplit(url)
    host = parts.hostname or ""
    literal = f"[{ip}]" if ":" in ip else ip
    netloc = f"{literal}:{parts.port}" if parts.port else literal
    pinned = parts._replace(netloc=netloc).geturl()
    host_header = f"{host}:{parts.port}" if parts.port else host
    extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
    return pinned, {"Host": host_header}, extensions


async def send_webhook(
    form: LeadForm, response_id: int, clean: dict, labels: dict, url: str, qualified: bool | None = None,
    quiz: dict | None = None,
) -> None:
    ip = await asyncio.to_thread(check_webhook_target, url)
    target, headers, extensions = pinned_request(url, ip)
    payload = {
        "event": "form.response",
        "form": {"id": form.id, "slug": form.slug, "title": form.title},
        "response_id": response_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "answers": {labels[k]: v for k, v in clean.items()},
        "answers_by_id": clean,
        "qualified": qualified,
    }
    if quiz is not None:
        payload["quiz"] = quiz
    # sem seguir redirect: um 302 pra rede interna furaria a checagem
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        r = await client.post(target, json=payload, headers=headers, extensions=extensions)
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code} {r.text[:200]}")
