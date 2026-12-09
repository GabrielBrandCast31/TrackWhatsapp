"""Envio de conversao para a Conversions API do Meta.

Para conversa vinda de Click to WhatsApp o evento tem uma forma especifica:

  action_source     = "business_messaging"
  messaging_channel = "whatsapp"
  user_data.ctwa_clid = <clid que veio no referral do webhook>   # NAO hasheado
  user_data.whatsapp_business_account_id = <WABA ID da linha>  # obrigatorio

O ctwa_clid e o que amarra a conversa de volta ao anuncio. O WABA ID diz a qual
conta do WhatsApp Business aquele clique pertence — a Meta pede os dois juntos
no evento de Click to WhatsApp.

`page_id` NAO serve aqui: na Conversions API for Business Messaging ele e o
identificador do canal Messenger (junto com o PSID). Com
`messaging_channel=whatsapp` e so `page_id`, a Meta recusa o evento com code 100 /
subcode 2804116 ("sem page_id nem whatsapp_business_account_id") — a mensagem
cita os dois porque e a mesma para todos os canais, mas no WhatsApp so o WABA
vale. Esta plataforma mandava o Page ID quando ele estava preenchido, e era por
isso que cliente com Page ID configurado continuava levando esse erro.

Linha da Evolution usa o app WhatsApp Business: o WABA ID dela e o da conta do
WhatsApp listada no Business Manager (Configuracoes do negocio -> Contas ->
Contas do WhatsApp), que existe quando o app esta ligado ao portfolio para
rodar anuncio Click to WhatsApp. Telefone e email, quando presentes, vao
hasheados em SHA-256 (normalizados antes).
"""

import hashlib
import re
import time

import httpx

GRAPH = "https://graph.facebook.com"


class CapiError(Exception):
    def __init__(self, message: str, http_status: int | None = None, body: dict | None = None):
        super().__init__(message)
        # resposta crua do destino, pra aparecer no historico mesmo quando falha
        self.http_status = http_status
        self.body = body


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_phone(phone: str | None) -> str | None:
    """E.164 sem '+' e sem separadores, minusculo, depois SHA-256."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    return _sha256(digits) if digits else None


def hash_email(email: str | None) -> str | None:
    if not email:
        return None
    return _sha256(email.strip().lower())


# Nome do evento que vai pro Meta: a lista de eventos da Conversions API for
# Business Messaging usa `LeadSubmitted` no lugar do `Lead` do pixel. Vale pros
# dois formatos (WABA e page_id); por dentro o evento continua `Lead`.
MESSAGING_EVENT_NAMES = {"Lead": "LeadSubmitted"}


def build_payload(
    *,
    event_name: str,
    event_id: str,
    ctwa_clid: str | None,
    phone: str | None,
    waba_id: str | None = None,
    page_id: str | None = None,
    email: str | None = None,
    value: float | None = None,
    currency: str = "BRL",
    event_time: int | None = None,
    test_event_code: str | None = None,
    extra_custom: dict | None = None,
) -> dict:
    user_data: dict = {}
    if ctwa_clid:
        user_data["ctwa_clid"] = ctwa_clid
    # so o WABA: `page_id` e do canal Messenger e, num evento de WhatsApp, nao
    # atende a exigencia (veja o topo do modulo). `page_id` continua aceito na
    # assinatura para nao quebrar quem chama, mas nao entra no evento.
    del page_id
    if waba_id:
        user_data["whatsapp_business_account_id"] = str(waba_id).strip()
    hashed_phone = hash_phone(phone)
    if hashed_phone:
        user_data["ph"] = [hashed_phone]
    hashed_email = hash_email(email)
    if hashed_email:
        user_data["em"] = [hashed_email]

    custom_data: dict = dict(extra_custom or {})
    if value is not None:
        custom_data["value"] = value
        custom_data["currency"] = currency

    event: dict = {
        "event_name": MESSAGING_EVENT_NAMES.get(event_name, event_name),
        "event_time": event_time or int(time.time()),
        "event_id": event_id,
        "action_source": "business_messaging",
        "messaging_channel": "whatsapp",
        "user_data": user_data,
    }
    if custom_data:
        event["custom_data"] = custom_data

    payload: dict = {"data": [event]}
    if test_event_code:
        payload["test_event_code"] = test_event_code
    return payload


def build_page_payload(
    *,
    event_name: str,
    event_id: str,
    ctwa_clid: str | None,
    phone: str | None,
    page_id: str | None,
    email: str | None = None,
    value: float | None = None,
    currency: str = "BRL",
    event_time: int | None = None,
    test_event_code: str | None = None,
    ad: dict | None = None,
) -> dict:
    """Variante do evento de Click to WhatsApp que vai com `page_id`, sem WABA.

    Corre em paralelo a `build_payload` (destino `meta_capi_page`), nao no lugar
    dele: e o formato que outra integracao usa e o Meta aceita — `user_data` com
    `ph` + `page_id` (a Pagina dona do anuncio) + `ctwa_clid`, evento
    `LeadSubmitted` e os dados do anuncio em `custom_data`. Assim linha sem WABA
    configurado ainda leva a conversao.
    """
    user_data: dict = {}
    hashed_phone = hash_phone(phone)
    if hashed_phone:
        user_data["ph"] = [hashed_phone]
    hashed_email = hash_email(email)
    if hashed_email:
        user_data["em"] = [hashed_email]
    if page_id:
        user_data["page_id"] = str(page_id).strip()
    if ctwa_clid:
        user_data["ctwa_clid"] = ctwa_clid

    name = MESSAGING_EVENT_NAMES.get(event_name, event_name)
    custom_data: dict = {k: v for k, v in (ad or {}).items() if v not in (None, "")}
    custom_data["status"] = name
    custom_data["currency"] = currency
    custom_data["lead_event_source"] = "WhatsApp"
    if value is not None:
        custom_data["value"] = value

    event: dict = {
        "event_name": name,
        "event_time": event_time or int(time.time()),
        "event_id": event_id,
        "action_source": "business_messaging",
        "messaging_channel": "whatsapp",
        "user_data": user_data,
        "custom_data": custom_data,
    }
    payload: dict = {"data": [event]}
    if test_event_code:
        payload["test_event_code"] = test_event_code
    return payload


def business_ids(cfg: dict) -> dict:
    """`page_id` / `waba_id` da linha, na forma que `build_payload` recebe.

    O que vale no evento de WhatsApp e o WABA do campo `meta_waba_id` do
    Rastreamento. O WABA da conexao Cloud API NAO entra aqui de proposito: o
    evento so vai com WABA quando ele foi preenchido no rastreamento.
    `page_id` segue aqui so para diagnostico.
    """
    return {
        "page_id": (cfg.get("meta_page_id") or "").strip() or None,
        "waba_id": (cfg.get("meta_waba_id") or "").strip() or None,
    }


def page_id_for(cfg: dict, source_app: str | None = None) -> str | None:
    """ID que vai em `user_data.page_id` no formato page: o dono do anuncio.

    O Meta exige que o `ctwa_clid` tenha sido gerado por esse mesmo ID. Lead que
    veio de anuncio no Instagram usa a conta do Instagram; o resto, a Pagina do
    Facebook. Com so um dos dois preenchido, vai o que tiver.
    """
    page = (cfg.get("meta_page_id") or "").strip() or None
    instagram = (cfg.get("meta_instagram_id") or "").strip() or None
    if (source_app or "").lower() == "instagram":
        return instagram or page
    return page or instagram


async def send(cfg: dict, payload: dict) -> tuple[int, dict]:
    """POST /{dataset_id}/events. Devolve (http_status, corpo)."""
    dataset = cfg.get("meta_dataset_id") or ""
    token = cfg.get("meta_capi_token") or ""
    if not dataset:
        raise CapiError("Dataset/Pixel ID do Meta nao configurado.")
    if not token:
        raise CapiError("Access token da Conversions API nao configurado.")

    version = cfg.get("graph_version") or "v21.0"
    url = f"{GRAPH}/{version}/{dataset}/events"
    from app.services import meta_app

    async def post(params: dict):
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(url, params=params, json=payload)
        try:
            return resp, resp.json()
        except ValueError:
            return resp, {"raw": resp.text[:2000]}

    # com a chave secreta do app da linha vai o appsecret_proof (app com "exigir
    # chave secreta" recusa sem ele); token de outro app nao bate: refaz sem a prova
    proof = meta_app.proof_params(cfg, token)
    resp, body = await post({"access_token": token, **proof})
    if proof and meta_app.is_proof_error(body):
        resp, body = await post({"access_token": token})

    if isinstance(body, dict) and "error" in body:
        err = body["error"]
        msg = err.get("error_user_msg") or err.get("message") or "Erro desconhecido."
        raise CapiError(
            f"{msg} (code {err.get('code')}, subcode {err.get('error_subcode')})", resp.status_code, body
        )

    return resp.status_code, body
