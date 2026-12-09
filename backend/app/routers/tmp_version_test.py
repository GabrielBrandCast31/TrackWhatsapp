"""DESCARTAVEL: descobre por que o teste rapido nao aparece em "Eventos de teste".

Manda, na v26.0, variacoes do mesmo evento — cada uma muda UMA coisa em relacao
ao envio da plataforma, ate chegar no formato do exemplo da Meta (que aparece).
Nada e gravado. Para apagar: este arquivo, a linha dele em main.py,
frontend/src/tabs/TmpVersionTest.tsx e a linha em Tracking.tsx.
"""
import json
import time
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app import meta_test
from app.db import get_session
from app.models import AdCampaign
from app.routers.evolution import _cfg, _require_any
from app.services import meta_app, meta_capi
from app.services.dispatch import ad_custom_data
from app.tracking import to_e164

router = APIRouter(prefix="/api/tmp-version-test", tags=["tmp"])

VERSION = "v26.0"


@router.post("/{number_id}")
async def compare(number_id: int, session: AsyncSession = Depends(get_session)):
    number = await _require_any(session, number_id)
    cfg = await _cfg(session, number)
    dataset = (cfg.get("meta_dataset_id") or "").strip()
    token = (cfg.get("meta_capi_token") or "").strip()
    code = (cfg.get("meta_test_event_code") or "").strip()
    if not (dataset and token and code):
        raise HTTPException(400, "Precisa de Pixel, token e código de teste salvos na linha.")
    leads = await meta_test.ad_leads(session, number.id, limit=1)
    if not leads:
        raise HTTPException(400, "A linha não tem lead de anúncio (com ctwa_clid).")
    contact = leads[0]
    page_id = meta_capi.page_id_for(cfg, contact.ad_source_app)
    if not page_id:
        raise HTTPException(400, "A linha não tem Page ID / ID do Instagram.")
    campaign = await session.get(AdCampaign, contact.source_id) if contact.source_id else None
    run = uuid.uuid4().hex[:5]
    now = int(time.time())

    def system_event(tag: str) -> dict:
        p = meta_capi.build_page_payload(
            event_name="Lead", event_id=f"iso{tag}-{run}", ctwa_clid=contact.ctwa_clid,
            phone=contact.phone_e164 or to_e164(contact.wa_id), page_id=page_id, event_time=now,
            ad=ad_custom_data(contact, campaign),
        )
        return p["data"][0]

    def minimal(name: str) -> dict:  # igual ao exemplo da Meta, com o clique do lead
        return {"action_source": "business_messaging", "custom_data": {"currency": "USD", "value": 100},
                "event_name": name, "event_time": now, "messaging_channel": "whatsapp",
                "user_data": {"ctwa_clid": contact.ctwa_clid, "page_id": page_id}}

    proof = meta_app.proof_params(cfg, token)
    variants = [
        ("1", "Igual à plataforma (JSON + appsecret_proof se houver)", "json", system_event("1"), proof),
        ("2", "Igual à plataforma, sem appsecret_proof", "json", system_event("2"), {}),
        ("3", "Igual à plataforma, enviado como formulário (igual ao Explorer)", "form", system_event("3"), {}),
        ("4", "Exemplo da Meta com o clique do lead — evento TestEvent (sem event_id)", "form", minimal("TestEvent"), {}),
        ("5", "Exemplo da Meta com o clique do lead — evento LeadSubmitted (sem event_id)", "form", minimal("LeadSubmitted"), {}),
    ]

    url = f"https://graph.facebook.com/{VERSION}/{dataset}/events"
    out = []
    async with httpx.AsyncClient(timeout=30) as client:
        for key, label, mode, event, extra in variants:
            params = {"access_token": token, **extra}
            try:
                if mode == "json":
                    resp = await client.post(url, params=params, json={"data": [event], "test_event_code": code})
                else:
                    resp = await client.post(url, data={**params, "data": json.dumps([event]), "test_event_code": code})
                try:
                    body = resp.json()
                except ValueError:
                    body = {"raw": resp.text[:500]}
                status = resp.status_code
            except httpx.HTTPError as exc:
                status, body = None, {"error": str(exc)}
            out.append({"key": key, "label": label, "event_name": event["event_name"],
                        "event_id": event.get("event_id") or "(sem)", "http_status": status,
                        "ok": bool(isinstance(body, dict) and body.get("events_received")), "response": body,
                        "sent": event})
    return {"test_code": code, "version": VERSION, "lead": contact.name, "page_id": page_id,
            "ctwa_clid": contact.ctwa_clid, "results": out}
