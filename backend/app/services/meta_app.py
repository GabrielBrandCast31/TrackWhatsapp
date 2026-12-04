"""App da Meta da linha: App ID + Chave secreta do app criado na conta do cliente.

Fluxo de quem configura: entra no Business Manager do cliente, cria o app,
gera o token num usuario do sistema e cria o Pixel/conjunto de dados. Com o ID
e a chave secreta desse app guardados na linha, a plataforma consegue:

* `appsecret_proof` — HMAC-SHA256 do token com a chave secreta. App com
  "Exigir chave secreta do app" ligado recusa chamada sem ele; aqui vai em todo
  envio da CAPI e na leitura dos anuncios. Se o token for de OUTRO app (ex.: o
  gerado direto no Events Manager), a prova nao bate e a Meta recusa — nesse
  caso a chamada e refeita sem a prova, entao configurar o app nunca derruba um
  envio que ja funcionava.
* conferir os tokens (`debug_token` com o token do app): valido ou nao, de qual
  app, usuario do sistema ou pessoa, quando expira e quais permissoes tem.
* trocar token de pessoa (curto, ~1h) pelo de longa duracao (~60 dias).
* conferir se o token alcanca o Pixel.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone

import httpx

GRAPH = "https://graph.facebook.com"


class AppError(Exception):
    pass


def creds(cfg: dict) -> tuple[str, str]:
    return (str(cfg.get("meta_app_id") or "").strip(), str(cfg.get("meta_app_secret") or "").strip())


def configured(cfg: dict) -> bool:
    app_id, secret = creds(cfg)
    return bool(app_id and secret)


def proof(token: str, secret: str) -> str:
    return hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()


def proof_params(cfg: dict, token: str) -> dict:
    """`{"appsecret_proof": ...}` quando a linha tem a chave secreta do app."""
    _, secret = creds(cfg)
    return {"appsecret_proof": proof(token, secret)} if secret and token else {}


def is_proof_error(body) -> bool:
    """A Meta recusou a prova (token de outro app ou chave errada)."""
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return False
    return "appsecret_proof" in str(body["error"].get("message") or "").lower()


def _version(cfg: dict) -> str:
    return cfg.get("graph_version") or "v21.0"


async def _get(cfg: dict, path: str, params: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(f"{GRAPH}/{_version(cfg)}/{path.lstrip('/')}", params=params)
    except httpx.HTTPError as exc:
        raise AppError(f"Não consegui falar com a Graph API: {exc}") from exc
    try:
        body = resp.json()
    except ValueError as exc:
        raise AppError(f"Resposta inválida da Graph API (HTTP {resp.status_code}).") from exc
    return body if isinstance(body, dict) else {"data": body}


def _error_text(body: dict) -> str:
    err = body.get("error") or {}
    msg = err.get("error_user_msg") or err.get("message") or "Erro desconhecido."
    return f"{msg} (code {err.get('code')})"


async def get_with_token(cfg: dict, path: str, token: str, **params) -> dict:
    """GET com o token da linha + appsecret_proof; sem a prova se ela nao bater."""
    body = await _get(cfg, path, {**params, "access_token": token, **proof_params(cfg, token)})
    if is_proof_error(body):
        body = await _get(cfg, path, {**params, "access_token": token})
    if "error" in body:
        raise AppError(_error_text(body))
    return body


def _app_token(cfg: dict) -> str:
    app_id, secret = creds(cfg)
    if not (app_id and secret):
        raise AppError("Preencha o App ID e a Chave secreta do app.")
    return f"{app_id}|{secret}"


async def app_info(cfg: dict) -> dict:
    """Confere App ID + chave: so o par certo consegue ler o proprio app."""
    app_id, _ = creds(cfg)
    body = await _get(cfg, app_id, {"fields": "id,name", "access_token": _app_token(cfg)})
    if "error" in body:
        raise AppError(_error_text(body))
    return {"id": str(body.get("id") or app_id), "name": body.get("name") or ""}


def _when(ts) -> str | None:
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts > 0 else None


async def debug_token(cfg: dict, token: str) -> dict:
    body = await _get(cfg, "debug_token", {"input_token": token, "access_token": _app_token(cfg)})
    if "error" in body:
        raise AppError(_error_text(body))
    data = body.get("data") or {}
    expires = _when(data.get("expires_at"))
    err = data.get("error") or {}
    return {
        "valid": bool(data.get("is_valid")),
        "app_id": str(data.get("app_id") or ""),
        "application": data.get("application") or "",
        # SYSTEM_USER (usuario do sistema), USER (pessoa), PAGE, APP
        "type": data.get("type") or "",
        "user_id": str(data.get("user_id") or ""),
        "expires_at": expires,      # None = nunca expira
        "data_access_expires_at": _when(data.get("data_access_expires_at")),
        "scopes": list(data.get("scopes") or []),
        "error": err.get("message") if isinstance(err, dict) else None,
    }


async def extend(cfg: dict, token: str) -> dict:
    """Token de pessoa -> longa duracao (~60 dias). Usuario do sistema nao precisa."""
    app_id, secret = creds(cfg)
    body = await _get(cfg, "oauth/access_token", {
        "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": secret,
        "fb_exchange_token": token,
    })
    if "error" in body or not body.get("access_token"):
        raise AppError(_error_text(body) if "error" in body else "A Meta não devolveu o token novo.")
    return {"access_token": body["access_token"], "expires_in": body.get("expires_in")}


# permissoes que cada token precisa ter (qualquer uma da lista serve)
NEEDS = {
    "meta_capi_token": [],                       # o teste de verdade e alcancar o Pixel
    "meta_ads_token": ["ads_read", "ads_management"],
}
LABELS = {"meta_capi_token": "Token da API de Conversões", "meta_ads_token": "Token de anúncios"}


def short_lived(info: dict) -> bool:
    """Token de pessoa que expira em menos de 2 dias: da para estender."""
    if info.get("type") != "USER" or not info.get("expires_at"):
        return False
    left = datetime.fromisoformat(info["expires_at"]) - datetime.now(timezone.utc)
    return left.total_seconds() < 2 * 86400


async def check(cfg: dict) -> dict:
    """Diagnostico completo do app, dos tokens e do Pixel da linha."""
    out: dict = {"app": None, "tokens": [], "pixel": None}
    try:
        out["app"] = {"ok": True, **(await app_info(cfg))}
    except AppError as exc:
        out["app"] = {"ok": False, "error": str(exc)}
        return out
    app_id = out["app"]["id"]

    seen: dict[str, dict] = {}
    for field in ("meta_capi_token", "meta_ads_token"):
        token = str(cfg.get(field) or "").strip()
        row: dict = {"field": field, "label": LABELS[field], "set": bool(token)}
        if not token:
            out["tokens"].append(row)
            continue
        if token in seen:  # o mesmo token nos dois campos
            row.update({**seen[token], "field": field, "label": LABELS[field], "same_as_capi": True})
            out["tokens"].append(row)
            continue
        try:
            info = await debug_token(cfg, token)
        except AppError as exc:
            row.update({"ok": False, "error": str(exc)})
            out["tokens"].append(row)
            continue
        missing = [] if not NEEDS[field] or set(NEEDS[field]) & set(info["scopes"]) else NEEDS[field]
        problems = []
        if not info["valid"]:
            problems.append(info["error"] or "token inválido ou expirado")
        if missing:
            problems.append(f"falta a permissão {' ou '.join(missing)}")
        row.update({
            **info,
            "ok": not problems,
            "same_app": info["app_id"] == app_id,
            "missing_scopes": missing,
            "can_extend": info["valid"] and short_lived(info),
            "problems": problems,
        })
        seen[token] = {k: v for k, v in row.items() if k not in ("field", "label")}
        out["tokens"].append(row)

    dataset = str(cfg.get("meta_dataset_id") or "").strip()
    token = str(cfg.get("meta_capi_token") or "").strip()
    if dataset and not dataset.isdigit():
        out["pixel"] = {"ok": False, "id": dataset, "error": "o Pixel / Dataset ID é só número"}
    elif dataset and token:
        try:
            px = await get_with_token(cfg, dataset, token, fields="id,name,last_fired_time")
            out["pixel"] = {"ok": True, "id": dataset, "name": px.get("name") or "",
                            "last_fired_time": px.get("last_fired_time")}
        except AppError as exc:
            out["pixel"] = {"ok": False, "id": dataset, "error": str(exc)}
    return out
