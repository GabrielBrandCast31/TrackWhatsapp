"""Aviso no WhatsApp do super admin a cada evento de conversao. Sem rede:

    cd backend && ./.venv/bin/python tests/test_conversion_alert.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'alert.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"
os.environ["SUPER_REPORT_POLL_SECONDS"] = "0"

from httpx import ASGITransport, AsyncClient

from app import auth, superadmin
from app.db import SessionLocal, init_db
from app.main import app
from app.models import AdCampaign, Contact, WaNumber
from app.services import evolution

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


sent: list[tuple[str, str, str]] = []


async def fake_send_text(cfg, to, text):
    sent.append((cfg.get("evo_instance"), to, text))
    return {"key": {"id": "x"}}


async def settle():
    for _ in range(20):
        if not superadmin._pending:
            return
        await asyncio.sleep(0.05)


async def main():
    evolution.send_text = fake_send_text
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        sender = WaNumber(label="Agência", phone_number_id="evo:ag", channel="evolution", evo_instance="ag",
                          webhook_token="ag", evo_state="open", active=True)
        client = WaNumber(label="Luis Leiloeiro", phone_number_id="evo:cl", channel="evolution", evo_instance="cl",
                          webhook_token="cl", evo_state="open", active=True)
        s.add_all([sender, client])
        await s.flush()
        s.add(AdCampaign(ad_id="AD9", campaign_name="Prédio Recife", ad_name="ADS 006"))
        lead = Contact(wa_id="5581999990001", name="Marluce", wa_number_id=client.id, ctwa_clid="C", source_id="AD9")
        owner = Contact(wa_id="5531988887777", name="Dono", wa_number_id=sender.id)
        s.add_all([lead, owner])
        await s.commit()
        LEAD, OWNER, SENDER = lead.id, owner.id, sender.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await http.get("/api/superadmin/settings", headers=H)
        check("vem desligado", r.json()["alert_on_conversion"] is False, r.json())

        await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Lead", "is_test": False})
        await settle()
        check("desligado: não avisa", sent == [], sent)

        r = await http.put("/api/superadmin/settings", headers=H, json={
            "report_phone": "31 98888-7777", "sender_number_id": SENDER, "alert_on_conversion": True})
        check("liga o aviso", r.status_code == 200 and r.json()["alert_on_conversion"], r.text)

        await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Lead", "is_test": False,
                                                             "value": 1500})
        await settle()
        check("avisa pela linha que envia, no número cadastrado", len(sent) == 1 and sent[0][0] == "ag"
              and sent[0][1] == "5531988887777", sent)
        text = sent[-1][2] if sent else ""
        check("mensagem tem cliente, evento, lead, valor e anúncio", "Luis Leiloeiro" in text and "LeadSubmitted" in text
              and "Marluce" in text and "1.500,00" in text and "Prédio Recife" in text, text)
        print("    ---\n    " + text.replace("\n", "\n    "))

        sent.clear()
        await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Purchase", "is_test": True})
        await settle()
        check("teste não avisa por padrão", sent == [], sent)
        await http.put("/api/superadmin/settings", headers=H, json={"alert_include_tests": True})
        await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Purchase", "is_test": True})
        await settle()
        check("com 'incluir testes' avisa, marcado como teste", len(sent) == 1 and "(teste)" in sent[0][2], sent)

        sent.clear()
        await http.post("/api/conversions", headers=H, json={"contact_id": OWNER, "event_name": "Lead", "is_test": False})
        await settle()
        check("conversão do próprio número do aviso não avisa (sem laço)", sent == [], sent)

        async def boom(cfg, to, text):
            raise RuntimeError("Evolution fora")
        evolution.send_text = boom
        r = await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Lead", "is_test": False})
        await settle()
        check("falha no aviso não derruba o disparo", r.status_code == 200, r.text)
        st = (await http.get("/api/superadmin/settings", headers=H)).json()["last_conversion_alert"]
        check("falha fica registrada para a tela", st and st["ok"] is False and "Evolution fora" in st["error"], st)
        evolution.send_text = fake_send_text

        # salvar a config enquanto um aviso esta saindo nao pode ser desfeito pelo aviso
        async def slow_send(cfg, to, text):
            await http.put("/api/superadmin/settings", headers=H, json={"alert_include_tests": False, "daily_time": "09:30"})
            return {}
        evolution.send_text = slow_send
        await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Lead", "is_test": False})
        await settle()
        st = (await http.get("/api/superadmin/settings", headers=H)).json()
        check("config salva durante o envio continua valendo", st["alert_include_tests"] is False
              and st["daily_time"] == "09:30" and st["last_conversion_alert"]["ok"], st)
        evolution.send_text = fake_send_text

        await http.put("/api/superadmin/settings", headers=H, json={"alert_on_conversion": False})
        sent.clear()
        await http.post("/api/conversions", headers=H, json={"contact_id": LEAD, "event_name": "Lead", "is_test": False})
        await settle()
        check("desligar volta a não avisar", sent == [], sent)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
