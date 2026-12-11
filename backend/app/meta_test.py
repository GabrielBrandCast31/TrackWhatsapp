"""Teste rapido do disparo de conversao para o Meta, logo depois de configurar
o rastreamento de um cliente.

Manda o evento de verdade para a Conversions API, mas SEMPRE com o
`test_event_code`: ele aparece em Gerenciador de Eventos → Testar eventos e nao
conta para otimizacao nem para relatorio. Com um lead escolhido, o teste entra
no historico de Conversoes marcado como teste (origem "teste_rapido"), com o
payload e a resposta de cada formato.

Usa um lead real da linha que veio de anuncio (tem `ctwa_clid`), porque e o
`ctwa_clid` que o Meta confere no evento de WhatsApp. Sem lead de anuncio ainda,
o evento sai sem ele: ainda confere Pixel, token e WABA/Page ID, mas o Meta pode
recusar por falta do clique — o resultado diz isso.

Os dois formatos saem como no disparo real (`dispatch._with_parallel`): com WABA,
o formato padrao; com Page ID/Instagram, o formato `page_id`.
"""

from __future__ import annotations

import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AdCampaign, Contact, Conversion, Dispatch, WaNumber
from app.services import meta_capi
from app.services.dispatch import ad_custom_data
from app.tracking import to_e164


class TestError(Exception):
    pass


FORMATS = {
    "meta_capi": "Formato padrão (WABA)",
    "meta_capi_page": "Formato page_id (Página/Instagram)",
}


async def ad_leads(session: AsyncSession, number_id: int, limit: int = 20) -> list[Contact]:
    """Leads da linha que vieram de anuncio, mais recentes primeiro."""
    rows = await session.execute(
        select(Contact)
        .where(Contact.wa_number_id == number_id, Contact.ctwa_clid.is_not(None), Contact.ctwa_clid != "")
        .order_by(Contact.id.desc())
        .limit(limit)
    )
    return list(rows.scalars().all())


def serialize_lead(c: Contact) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "phone": c.phone_e164 or to_e164(c.wa_id),
        "source_app": c.ad_source_app,
        "ad_id": c.source_id,
        "created_at": c.created_at.isoformat() if getattr(c, "created_at", None) else None,
    }


def _hint(error: str) -> str | None:
    """O que fazer, para os erros que mais aparecem na configuracao."""
    low = error.lower()
    if "subcode 33" in low or "does not exist" in low or "missing permissions" in low:
        return ("O token não alcança esse Pixel: confira se o ID é do conjunto de dados (Gerenciador de "
                "Eventos → Configurações) e se o usuário do sistema tem o Pixel atribuído com controle total "
                "— depois gere o token de novo.")
    if "code 190" in low or "access token" in low and ("expired" in low or "invalid" in low):
        return "Token inválido ou vencido: gere um novo no usuário do sistema e salve na linha."
    if "2804116" in low:
        return "Falta o WABA ID ou o Page ID / ID do Instagram da linha."
    if "ctwa_clid" in low:
        return "O Meta não aceitou o clique: teste com um lead que chegou por anúncio Click to WhatsApp."
    if "code 10" in low or "code 200" in low or "permission" in low:
        return "O token não tem permissão: gere com ads_management no usuário do sistema que tem o Pixel."
    return None


async def run(
    session: AsyncSession,
    number: WaNumber,
    cfg: dict,
    *,
    event_name: str,
    test_code: str,
    contact_id: int | None = None,
) -> dict:
    if not cfg.get("meta_dataset_id"):
        raise TestError("Preencha e salve o Pixel / Dataset ID antes de testar.")
    if not cfg.get("meta_capi_token"):
        raise TestError("Preencha e salve o token da API de Conversões antes de testar.")
    if not test_code:
        raise TestError(
            "Informe o código de teste: Gerenciador de Eventos → seu Pixel → Testar eventos → "
            "copie o código (ex.: TEST12345)."
        )

    contact: Contact | None = None
    if contact_id:
        contact = await session.get(Contact, contact_id)
        if contact is None or contact.wa_number_id != number.id:
            raise TestError("Lead não encontrado nesta linha.")
    else:
        leads = await ad_leads(session, number.id, limit=1)
        contact = leads[0] if leads else None

    ids = meta_capi.business_ids(cfg)
    page_id = meta_capi.page_id_for(cfg, contact.ad_source_app if contact else None)
    formats = []
    if ids["waba_id"]:
        formats.append("meta_capi")
    if page_id:
        formats.append("meta_capi_page")
    if not formats:
        raise TestError("Preencha o WABA ID, o Page ID ou o ID do Instagram da linha (basta um).")

    ctwa_clid = contact.ctwa_clid if contact else None
    phone = (contact.phone_e164 or to_e164(contact.wa_id)) if contact else to_e164(number.display_phone_number)
    campaign = await session.get(AdCampaign, contact.source_id) if contact and contact.source_id else None
    now = int(time.time())
    # um evento so, como no disparo real: os dois formatos com o mesmo event_id
    event_id = f"teste-{uuid.uuid4().hex[:12]}"

    results = []
    for fmt in formats:
        if fmt == "meta_capi":
            payload = meta_capi.build_payload(
                event_name=event_name, event_id=event_id, ctwa_clid=ctwa_clid, phone=phone,
                **ids, event_time=now, test_event_code=test_code,
                extra_custom={"lead_source": "whatsapp", "ad_id": contact.source_id}
                if contact and contact.source_id else None,
            )
        else:
            payload = meta_capi.build_page_payload(
                event_name=event_name, event_id=event_id, ctwa_clid=ctwa_clid, phone=phone,
                page_id=page_id, event_time=now, test_event_code=test_code,
                ad=ad_custom_data(contact, campaign) if contact else None,
            )
        row: dict = {"format": fmt, "label": FORMATS[fmt], "payload": payload}
        try:
            status, body = await meta_capi.send(cfg, payload)
            received = body.get("events_received") if isinstance(body, dict) else None
            row.update(ok=bool(received), http_status=status, response=body)
            if not received:
                row["error"] = "O Meta respondeu sem confirmar o evento recebido."
        except meta_capi.CapiError as exc:
            row.update(ok=False, http_status=exc.http_status, response=exc.body, error=str(exc),
                       hint=_hint(str(exc)))
        results.append(row)

    if contact is not None:
        conv = Conversion(
            contact_id=contact.id, event_name=event_name, event_id=event_id,
            currency=cfg.get("default_currency") or "BRL", is_test=True, source="teste_rapido",
            note=f"Teste rápido de disparo (código {test_code}).",
        )
        session.add(conv)
        await session.flush()
        for row in results:
            session.add(Dispatch(
                conversion_id=conv.id, destination=row["format"], status="ok" if row["ok"] else "error",
                http_status=row.get("http_status"), request_payload=row["payload"],
                response_body=row["response"] if isinstance(row.get("response"), dict) else {"data": row.get("response")},
                error=row.get("error"),
            ))
        await session.commit()
        from app import superadmin

        try:
            await superadmin.alert_conversion(session, conv)
        except Exception:  # noqa: BLE001 — aviso nunca derruba o teste
            pass

    return {
        "ok": all(r["ok"] for r in results),
        "event_name": meta_capi.MESSAGING_EVENT_NAMES.get(event_name, event_name),
        "test_code": test_code,
        "lead": serialize_lead(contact) if contact else None,
        "without_click": ctwa_clid is None,
        "results": results,
    }
