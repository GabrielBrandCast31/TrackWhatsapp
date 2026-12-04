"""Midia das conversas (foto, audio, video, figurinha, documento) para o CRM.

A mensagem gravada so tem o "envelope" da midia: tipo, mimetype, legenda,
duracao e, na Evolution, uma miniatura em base64. O arquivo em si fica no
WhatsApp, criptografado; quem sabe abrir e quem recebeu:

* Evolution: `POST /chat/getBase64FromMediaMessage/{instancia}` com a mensagem
  inteira (`key` + `message`, que traz a mediaKey). Mandando a mensagem completa
  a Evolution nao precisa ter guardado ela no banco dela — serve tambem para o
  que veio do "puxar historico". Se a instancia guarda a midia em S3/MinIO, o
  `mediaUrl` ja vem no payload e e baixado direto.
* Cloud API: `GET /{media_id}` devolve uma URL temporaria, baixada com o token.

O arquivo nao e gravado no banco: fica num cache em memoria, limitado, para
quem abre a mesma conversa duas vezes nao refazer o download.
"""

from __future__ import annotations

import base64
import logging
from collections import OrderedDict

import httpx

from app.services import evolution, whatsapp_cloud

log = logging.getLogger(__name__)

# tipo da mensagem -> o que a tela mostra
EVO_KINDS = {
    "imageMessage": "image",
    "audioMessage": "audio",
    "videoMessage": "video",
    "ptvMessage": "video",
    "stickerMessage": "sticker",
    "documentMessage": "document",
    "documentWithCaptionMessage": "document",
}
CLOUD_KINDS = {"image": "image", "audio": "audio", "video": "video", "sticker": "sticker", "document": "document"}

MAX_BYTES = 25 * 1024 * 1024        # um video maior que isso nao abre no painel
CACHE_BYTES = 120 * 1024 * 1024
TIMEOUT = 40


# so o que o navegador mostra sem executar nada; o resto vai como download
# generico. O mimetype vem de quem mandou a mensagem: um "documento" text/html
# ou image/svg+xml aberto no painel rodaria script na origem do painel.
SAFE_INLINE = {
    "image/jpeg", "image/png", "image/webp", "image/gif",
    "audio/ogg", "audio/mpeg", "audio/mp4", "audio/aac", "audio/amr", "audio/wav", "audio/webm",
    "video/mp4", "video/3gpp", "video/webm", "video/quicktime",
}
SAFE_DOWNLOAD = {
    "application/pdf", "application/zip", "text/csv",
    "application/msword", "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def safe_mime(mime: str) -> tuple[str, bool]:
    """(mimetype que pode ser servido, se pode abrir dentro da pagina)."""
    m = (mime or "").split(";")[0].strip().lower()
    if m in SAFE_INLINE:
        return m, True
    if m in SAFE_DOWNLOAD:
        return m, False
    return "application/octet-stream", False


class MediaError(Exception):
    pass


def _evo_node(raw: dict) -> tuple[str | None, dict]:
    """(tipo, objeto da midia) dentro de `raw.message`, abrindo os embrulhos
    (efemera, ver uma vez, documento com legenda)."""
    msg = raw.get("message") if isinstance(raw, dict) else None
    for _ in range(4):
        if not isinstance(msg, dict):
            return None, {}
        for wrapper in ("ephemeralMessage", "viewOnceMessage", "viewOnceMessageV2", "viewOnceMessageV2Extension"):
            if isinstance(msg.get(wrapper), dict):
                msg = msg[wrapper].get("message")
                break
        else:
            break
    if not isinstance(msg, dict):
        return None, {}
    for key in EVO_KINDS:
        node = msg.get(key)
        if isinstance(node, dict):
            if key == "documentWithCaptionMessage":
                inner = (node.get("message") or {}).get("documentMessage")
                return key, inner if isinstance(inner, dict) else node
            return key, node
    return None, {}


def info(msg_type: str | None, raw: dict | None) -> dict | None:
    """O que a tela precisa saber da midia sem baixar o arquivo, ou None se a
    mensagem nao tem midia."""
    raw = raw if isinstance(raw, dict) else {}
    key, node = _evo_node(raw)
    if key:
        thumb = node.get("jpegThumbnail")
        out = {
            "kind": EVO_KINDS[key],
            "mimetype": str(node.get("mimetype") or "")[:100],
            "caption": str(node.get("caption") or "")[:2000],
            "filename": str(node.get("fileName") or node.get("title") or "")[:200],
            "seconds": int(node.get("seconds") or 0) or None,
            "voice": bool(node.get("ptt")),
            # miniatura borrada que o WhatsApp manda junto (so se vier como texto
            # base64; algumas versoes mandam um objeto de bytes, que nao serve)
            "thumb": thumb if isinstance(thumb, str) and len(thumb) < 60_000 else None,
        }
        return out
    kind = CLOUD_KINDS.get(str(raw.get("type") or msg_type or ""))
    node = raw.get(raw.get("type") or "") if kind else None
    if kind and isinstance(node, dict) and node.get("id"):
        return {
            "kind": kind,
            "mimetype": str(node.get("mime_type") or "")[:100],
            "caption": str(node.get("caption") or "")[:2000],
            "filename": str(node.get("filename") or "")[:200],
            "seconds": None,
            "voice": bool(node.get("voice")),
            "thumb": None,
        }
    return None


# ---------------------------------------------------------------------------
# cache em memoria
# ---------------------------------------------------------------------------

_cache: OrderedDict[int, tuple[bytes, str]] = OrderedDict()
_cache_size = 0


def _cache_get(message_id: int) -> tuple[bytes, str] | None:
    hit = _cache.get(message_id)
    if hit is not None:
        _cache.move_to_end(message_id)
    return hit


def _cache_put(message_id: int, data: bytes, mimetype: str) -> None:
    global _cache_size
    if len(data) > CACHE_BYTES // 4:
        return
    if message_id in _cache:
        _cache_size -= len(_cache.pop(message_id)[0])
    _cache[message_id] = (data, mimetype)
    _cache_size += len(data)
    while _cache_size > CACHE_BYTES and _cache:
        _, (old, _m) = _cache.popitem(last=False)
        _cache_size -= len(old)


def cache_clear() -> None:
    global _cache_size
    _cache.clear()
    _cache_size = 0


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------

def _clean_mime(m: str | None, fallback: str) -> str:
    m = (m or "").split(";")[0].strip().lower()
    return m if "/" in m else fallback


async def _from_url(url: str, headers: dict | None = None) -> tuple[bytes, str]:
    """Baixa em partes e para no limite: um arquivo enorme nao entra inteiro na memoria."""
    too_big = MediaError("arquivo grande demais para abrir no painel")
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
        async with client.stream("GET", url, headers=headers or {}) as resp:
            if resp.status_code >= 400:
                raise MediaError(f"o arquivo não está mais disponível (HTTP {resp.status_code})")
            try:
                if int(resp.headers.get("content-length") or 0) > MAX_BYTES:
                    raise too_big
            except ValueError:
                pass
            chunks, total = [], 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > MAX_BYTES:
                    raise too_big
                chunks.append(chunk)
            return b"".join(chunks), resp.headers.get("content-type", "")


async def _evolution(cfg: dict, raw: dict, mime_hint: str) -> tuple[bytes, str]:
    media_url = raw.get("mediaUrl") or (raw.get("message") or {}).get("mediaUrl")
    if isinstance(media_url, str) and media_url.startswith(("http://", "https://")):
        try:
            data, ctype = await _from_url(media_url)
            return data, _clean_mime(ctype, mime_hint)
        except (MediaError, httpx.HTTPError) as exc:
            log.info("midia: mediaUrl falhou (%s), pedindo para a Evolution", exc)
    _, node = _evo_node(raw)
    try:
        if int(node.get("fileLength") or 0) > MAX_BYTES:
            raise MediaError("arquivo grande demais para abrir no painel")
    except (TypeError, ValueError):
        pass
    key = raw.get("key") or {}
    if not key.get("id"):
        raise MediaError("mensagem sem id: não dá para pedir o arquivo à Evolution")
    path = f"/chat/getBase64FromMediaMessage/{evolution._instance(cfg)}"
    full = {"key": key, "message": raw.get("message") or {}}
    body = None
    error = None
    # 1) a mensagem inteira (traz a mediaKey: serve mesmo se a Evolution nao
    #    guardou a mensagem); 2) so a chave, para a Evolution achar no banco dela
    #    — caso a mediaKey tenha chegado num formato que ela nao decifra.
    for attempt in ({"message": full, "convertToMp4": False}, {"message": {"key": key}, "convertToMp4": False}):
        try:
            body = await evolution._request(cfg, "POST", path, json=attempt)
            if isinstance(body, dict) and body.get("base64"):
                break
        except evolution.EvolutionError as exc:
            error = exc
            if "HTTP 401" in str(exc) or "HTTP 404" in str(exc) and "instance" in str(exc).lower():
                break
    if not (isinstance(body, dict) and body.get("base64")) and error is not None:
        raise MediaError(str(error))
    b64 = body.get("base64") if isinstance(body, dict) else None
    if not b64:
        raise MediaError("a Evolution não devolveu o arquivo")
    if "," in b64[:100] and b64.startswith("data:"):
        b64 = b64.split(",", 1)[1]
    if len(b64) > MAX_BYTES * 4 // 3 + 4:
        raise MediaError("arquivo grande demais para abrir no painel")
    try:
        data = base64.b64decode(b64)
    except ValueError as exc:
        raise MediaError("arquivo em base64 inválido") from exc
    return data, _clean_mime(body.get("mimetype"), mime_hint)


async def _cloud(cfg: dict, raw: dict, mime_hint: str) -> tuple[bytes, str]:
    node = raw.get(raw.get("type") or "") or {}
    media_id = node.get("id")
    if not media_id:
        raise MediaError("mensagem sem id de mídia")
    try:
        headers = whatsapp_cloud._auth(cfg)
    except whatsapp_cloud.CloudAPIError as exc:
        raise MediaError(str(exc)) from exc
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.get(f"{whatsapp_cloud._base(cfg)}/{media_id}", headers=headers)
    try:
        meta = whatsapp_cloud._unwrap(resp)
    except whatsapp_cloud.CloudAPIError as exc:
        raise MediaError(f"a Meta não liberou o arquivo: {exc}") from exc
    if not meta.get("url"):
        raise MediaError("a Meta não devolveu o endereço do arquivo")
    data, ctype = await _from_url(meta["url"], headers)
    return data, _clean_mime(meta.get("mime_type") or ctype, mime_hint)


async def fetch(message_id: int, channel: str, cfg: dict, msg_type: str | None, raw: dict) -> tuple[bytes, str]:
    """(bytes, mimetype) do arquivo da mensagem. Levanta MediaError."""
    hit = _cache_get(message_id)
    if hit is not None:
        return hit
    meta = info(msg_type, raw)
    if meta is None:
        raise MediaError("essa mensagem não tem foto, áudio ou arquivo")
    fallback = meta["mimetype"] or {"image": "image/jpeg", "audio": "audio/ogg", "video": "video/mp4",
                                    "sticker": "image/webp"}.get(meta["kind"], "application/octet-stream")
    fallback = _clean_mime(fallback, "application/octet-stream")
    if channel == "evolution":
        data, mime = await _evolution(cfg, raw, fallback)
    else:
        data, mime = await _cloud(cfg, raw, fallback)
    if len(data) > MAX_BYTES:
        raise MediaError("arquivo grande demais para abrir no painel")
    _cache_put(message_id, data, mime)
    return data, mime
