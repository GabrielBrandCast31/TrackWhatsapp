"""Teste rapido de disparo para o Meta (Rastreamento → Testar disparo). Sem rede:

    cd backend && ./.venv/bin/python tests/test_meta_quick_test.py
"""
import asyncio, json, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'meta_qt.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app import auth
from app.db import SessionLocal, init_db
from app.main import app
from app.models import Contact, Conversion, WaNumber

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


sent: list[dict] = []


def fake_graph(request: httpx.Request) -> httpx.Response:
    path = request.url.path.split("/", 2)[-1]
    if path == "999/events":  # Pixel que o token nao alcanca
        return httpx.Response(400, json={"error": {
            "message": "Unsupported post request. Object with ID '999' does not exist, cannot be loaded due to "
                       "missing permissions", "code": 100, "error_subcode": 33}})
    if path.endswith("/events"):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"events_received": 1, "fbtrace_id": "x"})
    return httpx.Response(404, json={"error": {"message": "?", "code": 803}})


_Real = httpx.AsyncClient


class Fake(_Real):
    def __init__(self, *a, **kw):
        kw["transport"] = httpx.MockTransport(fake_graph)
        super().__init__(*a, **kw)


async def main():
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        n = WaNumber(label="Clínica", phone_number_id="evo:c", channel="evolution", evo_instance="c",
                     webhook_token="t", display_phone_number="5531988887777",
                     overrides={"meta_dataset_id": "555", "meta_capi_token": "EAAx", "meta_waba_id": "777"})
        s.add(n)
        await s.flush()
        s.add_all([
            Contact(wa_id="5531900000001", name="Antigo", wa_number_id=n.id, ctwa_clid="CLID_OLD", source_id="AD1"),
            Contact(wa_id="5531900000002", name="Sem anúncio", wa_number_id=n.id),
            Contact(wa_id="5531900000003", name="Ana", wa_number_id=n.id, ctwa_clid="CLID_ANA", source_id="AD2",
                    ad_source_app="instagram"),
        ])
        await s.commit()
        NID = n.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}
        url = f"/api/evolution/instances/{NID}/meta-test"

        leads = (await http.get(f"{url}/leads", headers=H)).json()
        check("lista só leads de anúncio, recente primeiro", [l["name"] for l in leads] == ["Ana", "Antigo"], leads)

        r = await http.post(url, headers=H, json={"event_name": "Lead"})
        check("sem código de teste -> 400 explicando onde pegar", r.status_code == 400
              and "Testar eventos" in r.json()["detail"], r.text)
        r = await http.post(url, headers=H, json={"event_name": "__objective__", "test_event_code": "TEST1"})
        check("evento interno não vale", r.status_code == 400, r.text)

        httpx.AsyncClient = Fake
        try:
            r = await http.post(url, headers=H, json={"event_name": "Lead", "test_event_code": "TEST123"})
            d = r.json()
            ev = sent[-1]
            check("dispara com o lead de anúncio mais recente", r.status_code == 200 and d["ok"]
                  and d["lead"]["name"] == "Ana" and ev["data"][0]["user_data"]["ctwa_clid"] == "CLID_ANA", d)
            check("sempre com o test_event_code", ev.get("test_event_code") == "TEST123", ev)
            check("evento de WhatsApp: LeadSubmitted + WABA", d["event_name"] == "LeadSubmitted"
                  and ev["data"][0]["user_data"]["whatsapp_business_account_id"] == "777", ev)

            async with SessionLocal() as s:
                row = await s.get(WaNumber, NID)
                check("código fica salvo para o próximo teste", row.overrides["meta_test_event_code"] == "TEST123")
                convs = (await s.execute(select(Conversion))).scalars().all()
                check("entra no histórico como teste rápido, com o envio", len(convs) == 1 and convs[0].is_test
                      and convs[0].source == "teste_rapido" and convs[0].event_id == ev["data"][0]["event_id"], convs)
                row.overrides = {**row.overrides, "meta_page_id": "PAGE", "meta_instagram_id": "IG"}
                await s.commit()

            sent.clear()
            leads_by = {l["name"]: l["id"] for l in leads}
            r = await http.post(url, headers=H, json={"event_name": "Purchase", "contact_id": leads_by["Antigo"]})
            d = r.json()
            check("com Page ID sai também o formato page_id; código salvo vale",
                  [x["format"] for x in d["results"]] == ["meta_capi", "meta_capi_page"] and len(sent) == 2
                  and all(e["test_event_code"] == "TEST123" for e in sent), d)
            check("lead do Facebook vai com o Page ID", sent[1]["data"][0]["user_data"]["page_id"] == "PAGE", sent[1])

            async with SessionLocal() as s:
                other = WaNumber(label="Outra", phone_number_id="evo:o", channel="evolution", evo_instance="o", webhook_token="o")
                s.add(other)
                await s.flush()
                stranger = Contact(wa_id="5531900000009", wa_number_id=other.id, ctwa_clid="X")
                s.add(stranger)
                await s.commit()
                SID = stranger.id
            r = await http.post(url, headers=H, json={"event_name": "Lead", "contact_id": SID})
            check("lead de outra linha -> 400", r.status_code == 400, r.text)

            async with SessionLocal() as s:
                row = await s.get(WaNumber, NID)
                row.overrides = {**row.overrides, "meta_dataset_id": "999"}
                await s.commit()
            r = await http.post(url, headers=H, json={"event_name": "Lead"})
            d = r.json()
            bad = d["results"][0]
            check("Pixel sem acesso: falha com o motivo e o que fazer", r.status_code == 200 and not d["ok"]
                  and "subcode 33" in bad["error"] and "atribuído" in (bad.get("hint") or ""), bad)
        finally:
            httpx.AsyncClient = _Real

        r = await http.post(url, json={"event_name": "Lead"})
        check("sem login -> 401", r.status_code == 401)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
