"""Mesmo lead pelo site E por anuncio: linha do tempo de toques e o cruzamento na aba Jornadas.

Sem rede:

    cd backend && ./.venv/bin/python tests/test_lead_touches.py

Sai com codigo 1 se qualquer checagem falhar.
"""
import asyncio, hashlib, hmac, json, os, pathlib, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'touches.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app import auth
from app.db import SessionLocal, init_db
from app.evolution_ingest import build_simulated_payload, ingest_event
from app.main import app
from app.models import Contact, ContactTouch, WaNumber

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


SECRET = "segredo-do-app"
PNID = "1029384756"
TL1 = "1790195601229_17901956838213"
TL2 = "1790195601229_17901956838299"
TL3 = "1790195601229_17901956838300"
TL4 = "1790195601229_17901956838411"


def signed(payload: dict) -> tuple[bytes, dict]:
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"x-hub-signature-256": sig, "content-type": "application/json"}


def cloud(messages: list[dict]) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "5531900000000", "phone_number_id": PNID},
            "contacts": [{"wa_id": m["from"], "profile": {"name": "Lead"}} for m in messages],
            "messages": messages,
        }}]}],
    }


def msg(wa_id: str, wamid: str, text: str, ago: int, clid: str | None = None, app_: str = "instagram") -> dict:
    m = {
        "from": wa_id, "id": wamid, "type": "text", "text": {"body": text},
        "timestamp": str(int((datetime.now(timezone.utc) - timedelta(seconds=ago)).timestamp())),
    }
    if clid:
        m["referral"] = {"source_url": f"https://{app_}.com/p/1", "source_id": f"ad-{clid}", "source_type": "ad",
                         "headline": "Implante em 1 dia", "ctwa_clid": clid}
    return m


async def site_visit(http, key: str, tl: str, ago: int, utm: dict, click_ids: dict | None = None):
    base = {"k": key, "tl": tl, "visitor_id": f"v-{tl}", "session_id": f"s-{tl}", "page_path": "/",
            "landing_page": "/", "hostname": "clinica.com.br", "page_url": "https://clinica.com.br/",
            "utm": utm, "first_touch": utm, "click_ids": click_ids or {}}
    for name, delta in (("page_view", 0), ("click_whatsapp", -30)):
        r = await http.post("/t/collect", content=json.dumps({
            **base, "event_name": name,
            "event_time": (datetime.now(timezone.utc) - timedelta(seconds=ago + delta)).isoformat(),
        }), headers={"Content-Type": "text/plain"})
        assert r.status_code == 204, r.text


async def post(http, messages):
    raw, headers = signed(cloud(messages))
    r = await http.post("/webhook/whatsapp", content=raw, headers=headers)
    assert r.status_code == 200, r.text


async def contact_by(wa_id: str) -> Contact:
    async with SessionLocal() as s:
        return (await s.execute(select(Contact).where(Contact.wa_id == wa_id))).scalars().one()


async def touch_count(contact_id: int) -> int:
    async with SessionLocal() as s:
        return (await s.execute(select(func.count(ContactTouch.id)).where(ContactTouch.contact_id == contact_id))).scalar()


async def main():
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        line = WaNumber(label="Clínica Cloud", channel="cloud", phone_number_id=PNID, access_token="EAAG",
                        app_secret=SECRET, verify_token="vt", site_key="SITEKEY", active=True, overrides={})
        evo = WaNumber(label="Clínica Evo", channel="evolution", phone_number_id="evo:clinica",
                       evo_instance="clinica", webhook_token="tok", site_key="EVOKEY", active=True, overrides={})
        s.add_all([line, evo])
        await s.commit()
        line_id, evo_id = line.id, evo.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("só anúncio (antes de qualquer clique no site, pra não cair no match temporal)")
        await post(http, [msg("5531988880003", "wamid.C1", "Oi", 5000, clid="CLID-C")])

        print("caminho 1: Google -> site -> WhatsApp; depois anuncio Meta (mesmo numero)")
        google = {"source": "google", "medium": "cpc", "campaign": "implante-busca"}
        await site_visit(http, "SITEKEY", TL1, 900, google, {"gclid": "GCLID-A"})
        await post(http, [msg("5531988880001", "wamid.A1", f"Olá!\n\ntl={TL1}", 800)])
        a = await contact_by("5531988880001")
        before = {"utm": dict(a.utm or {}), "last_utm": dict(a.last_utm or {}), "gclid": a.gclid}
        check("lead ligado à jornada do Google", a.transaction_id == TL1 and a.gclid == "GCLID-A")

        await post(http, [msg("5531988880001", "wamid.A2", "Vi o anúncio", 100, clid="CLID-A")])
        a = await contact_by("5531988880001")
        async with SessionLocal() as s:
            n = (await s.execute(select(func.count(Contact.id)).where(Contact.wa_id == "5531988880001"))).scalar()
        check("continua sendo UM lead", n == 1)
        check("ganhou o ctwa_clid do anúncio", a.ctwa_clid == "CLID-A")
        check("atribuição do lead (utm/last_utm/gclid) não mudou",
              before == {"utm": dict(a.utm or {}), "last_utm": dict(a.last_utm or {}), "gclid": a.gclid})

        r = await http.get(f"/api/journeys/contact/{a.id}/timeline", headers=H)
        t = r.json()
        kinds = [x["kind"] for x in t["touches"]]
        check("timeline responde", r.status_code == 200, r.text)
        check("toques em ordem: site e depois anúncio", kinds == ["site", "ad"], kinds)
        check("primeira origem é o site do Google", "Google" in (t["first_origin"] or {}).get("label", ""), t["first_origin"])
        check("última origem é o anúncio (Instagram)", (t["last_origin"] or {}).get("label") == "Anúncio Instagram",
              t["last_origin"])
        check("marcado como site + anúncio", t["site_and_ad"] is True)
        check("passo do WhatsApp na linha do tempo", any(x["kind"] == "whatsapp" for x in t["steps"]))
        check("toques gravados, não inferidos", not any(x["inferred"] for x in t["touches"]))

        print("reentrega e segundo anúncio")
        await post(http, [msg("5531988880001", "wamid.A2", "Vi o anúncio", 100, clid="CLID-A")])
        check("reentrega não duplica toque", await touch_count(a.id) == 2)
        await post(http, [msg("5531988880001", "wamid.A3", "De novo", 50, clid="CLID-A2", app_="facebook")])
        a = await contact_by("5531988880001")
        check("ctwa_clid das conversões continua o primeiro", a.ctwa_clid == "CLID-A")
        t = (await http.get(f"/api/journeys/contact/{a.id}/timeline", headers=H)).json()
        check("segundo anúncio entra na linha do tempo", [x["kind"] for x in t["touches"]] == ["site", "ad", "ad"])
        check("última origem passa a ser o anúncio novo", t["last_origin"]["label"] == "Anúncio Facebook", t["last_origin"])

        print("nova visita ao site de quem já tem jornada")
        await site_visit(http, "SITEKEY", TL3, 40, {"source": "instagram", "medium": "social"})
        await post(http, [msg("5531988880001", "wamid.A4", f"Voltei\n\ntl={TL3}", 10)])
        a = await contact_by("5531988880001")
        check("jornada ligada (TL_ID) não muda", a.transaction_id == TL1)
        t = (await http.get(f"/api/journeys/contact/{a.id}/timeline", headers=H)).json()
        sites = [x for x in t["touches"] if x["kind"] == "site"]
        check("a visita nova entra na linha do tempo", len(sites) == 2 and sites[-1]["detail"]["transaction_id"] == TL3)

        print("TL_ID de outra pessoa ou inventado não entra")
        n0 = await touch_count(a.id)
        await post(http, [msg("5531988880001", "wamid.A5", "tl=1790195601229_17901956830000", 8)])
        check("TL_ID sem eventos é ignorado", await touch_count(a.id) == n0)

        print("caminho 2: anúncio primeiro, depois o site")
        await post(http, [msg("5531988880002", "wamid.B1", "Oi, vi no Insta", 700, clid="CLID-B")])
        await site_visit(http, "SITEKEY", TL2, 300, {"source": "google", "medium": "organic"})
        await post(http, [msg("5531988880002", "wamid.B2", f"Olhei o site\n\ntl={TL2}", 200)])
        b = await contact_by("5531988880002")
        check("lead do anúncio ligado à jornada depois", b.transaction_id == TL2 and b.ctwa_clid == "CLID-B")
        t = (await http.get(f"/api/journeys/contact/{b.id}/timeline", headers=H)).json()
        check("toques em ordem: anúncio e depois site", [x["kind"] for x in t["touches"]] == ["ad", "site"])

        print("lead antigo (sem toques gravados)")
        async with SessionLocal() as s:
            old = Contact(wa_id="5531988880004", wa_number_id=line_id, utm={}, transaction_id=TL4,
                          ctwa_clid="CLID-OLD", source_id="ad-old", ad_source_app="facebook",
                          created_at=datetime.now(timezone.utc) - timedelta(days=2),
                          scheduled_at=datetime.now(timezone.utc) - timedelta(days=1))
            s.add(old)
            await s.commit()
            old_id = old.id
        t = (await http.get(f"/api/journeys/contact/{old_id}/timeline", headers=H)).json()
        check("lead antigo: site e anúncio inferidos", {x["kind"] for x in t["touches"]} == {"site", "ad"}
              and all(x["inferred"] for x in t["touches"]), t["touches"])
        check("etapa (agendado) aparece nos passos", any(x.get("stage") == "agendado" for x in t["steps"]))

        print("aba Jornadas: cruzamento site + anúncio")
        o = (await http.get(f"/api/journeys/overview?number_id={line_id}", headers=H)).json()
        cc = o.get("cross_channel") or {}
        check("3 leads com site e anúncio", cc.get("both") == 3, cc)
        check("1 só anúncio", cc.get("ad_only") == 1, cc)
        check("ordem: site antes (2) / anúncio antes (1)", cc.get("site_first") == 2 and cc.get("ad_first") == 1, cc)
        check("caminhos listados", sum(p["leads"] for p in cc.get("paths", [])) == 3, cc.get("paths"))

        print("TL_ID já ligado a outro lead não entra")
        n0 = await touch_count(a.id)
        await post(http, [msg("5531988880001", "wamid.A6", f"tl={TL2}", 5)])
        check("TL_ID de outro lead é ignorado", await touch_count(a.id) == n0)

        print("desligar a jornada tira a visita da linha do tempo")
        r = await http.delete(f"/api/journeys/contact/{b.id}/link", headers=H)
        t = (await http.get(f"/api/journeys/contact/{b.id}/timeline", headers=H)).json()
        check("só sobra o anúncio", [x["kind"] for x in t["touches"]] == ["ad"], t["touches"])

        print("Evolution: anúncio para quem já é lead do site")
        await site_visit(http, "EVOKEY", "1790195601229_17901956839999", 500, google, {"gclid": "GCLID-E"})
        async with SessionLocal() as s:
            number = await s.get(WaNumber, evo_id)
            p = build_simulated_payload(instance="clinica", wa_id="5511900000009", name="Evo", ctwa_clid=None,
                                        ad_id=None, source_url=None, text="Oi\n\ntl=1790195601229_17901956839999")
            p["data"]["key"]["id"] = "EVO1"
            await ingest_event(s, p, number)
            p = build_simulated_payload(instance="clinica", wa_id="5511900000009", name="Evo", ctwa_clid="CLID-E",
                                        ad_id="ad-e", source_url=None, text="Vi o anúncio")
            p["data"]["key"]["id"] = "EVO2"
            await ingest_event(s, p, number)
        e = await contact_by("5511900000009")
        t = (await http.get(f"/api/journeys/contact/{e.id}/timeline", headers=H)).json()
        check("Evolution: site + anúncio no mesmo lead", [x["kind"] for x in t["touches"]] == ["site", "ad"]
              and e.ctwa_clid == "CLID-E", t["touches"])

        r = await http.get(f"/api/journeys/contact/{a.id}/timeline")
        check("sem login: 401", r.status_code == 401, r.status_code)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
