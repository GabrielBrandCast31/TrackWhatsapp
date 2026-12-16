"""Mover o lead a mao para o fechamento dispara Purchase (com o valor) e o evento de MQL. Sem rede:

    cd backend && ./.venv/bin/python tests/test_close_events.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'close.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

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


async def events(contact_id):
    async with SessionLocal() as s:
        rows = (await s.execute(select(Conversion).where(Conversion.contact_id == contact_id)
                                .order_by(Conversion.id))).scalars().all()
        return [(c.event_name, c.value, c.source, c.is_test) for c in rows]


async def main():
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        line = WaNumber(label="Clínica", phone_number_id="evo:a", channel="evolution", evo_instance="a",
                        webhook_token="a", overrides={})
        s.add(line)
        await s.flush()
        a = Contact(wa_id="5531900000001", wa_number_id=line.id, utm={}, ctwa_clid="C1", stage="agendado")
        b = Contact(wa_id="5531900000002", wa_number_id=line.id, utm={}, ctwa_clid="C2", stage="conversando")
        c = Contact(wa_id="5531900000003", wa_number_id=line.id, utm={}, ctwa_clid="C3", stage="novo")
        d = Contact(wa_id="5531900000004", wa_number_id=line.id, utm={}, stage="novo")
        s.add_all([a, b, c, d])
        await s.flush()
        s.add(Conversion(contact_id=c.id, event_name="QualifiedLead", event_id="ql-c"))
        await s.commit()
        L, A, B, C, D = line.id, a.id, b.id, c.id, d.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("padrão")
        cfg = (await http.get(f"/api/crm/numbers/{L}/close-events", headers=H)).json()
        check("ligado por padrão, MQL = QualifiedLead; no orçamento desligado",
              cfg == {"purchase": True, "mql": True, "mql_event": "QualifiedLead", "mql_on_quote": False}, cfg)

        print("venda com valor")
        r = await http.patch(f"/api/crm/contacts/{A}", headers=H, json={"stage": "fechado", "deal_value": 2500})
        check("move e responde", r.status_code == 200 and r.json()["stage"] == "fechado", r.text)
        check("avisa o que disparou", [e["event_name"] for e in r.json()["auto_events"]] == ["QualifiedLead", "Purchase"],
              r.json().get("auto_events"))
        ev = await events(A)
        check("MQL + Purchase com o valor da venda, reais (não teste)",
              ev == [("QualifiedLead", None, "etapa", False), ("Purchase", 2500.0, "etapa", False)], ev)

        print("ir e voltar não duplica")
        await http.patch(f"/api/crm/contacts/{A}", headers=H, json={"stage": "agendado"})
        r = await http.patch(f"/api/crm/contacts/{A}", headers=H, json={"stage": "fechado", "deal_value": 2500})
        check("nenhum evento novo", len(await events(A)) == 2 and r.json()["auto_events"] == [], await events(A))

        print("editar o valor sem mover não dispara")
        await http.patch(f"/api/crm/contacts/{A}", headers=H, json={"stage": "fechado", "deal_value": 3000})
        check("continua com 2 eventos", len(await events(A)) == 2)

        print("fechado sem valor")
        r = await http.patch(f"/api/crm/contacts/{B}", headers=H, json={"stage": "fechado"})
        ev = await events(B)
        check("só o MQL (Purchase sem valor não sai)", ev == [("QualifiedLead", None, "etapa", False)], ev)

        print("lead que já era MQL")
        await http.patch(f"/api/crm/contacts/{C}", headers=H, json={"stage": "fechado", "deal_value": 900})
        ev = await events(C)
        check("não manda MQL de novo, só o Purchase",
              [e[0] for e in ev] == ["QualifiedLead", "Purchase"] and ev[1][1] == 900.0, ev)

        print("outras etapas não disparam")
        await http.patch(f"/api/crm/contacts/{D}", headers=H, json={"stage": "agendado", "quote_value": 700})
        check("orçamento não dispara nada", await events(D) == [])

        print("MQL no orçamento")
        async with SessionLocal() as s:
            q1 = Contact(wa_id="5531900000011", wa_number_id=L, utm={}, stage="conversando")
            q2 = Contact(wa_id="5531900000012", wa_number_id=L, utm={}, stage="conversando")
            s.add_all([q1, q2])
            await s.commit()
            Q1, Q2 = q1.id, q2.id
        r = await http.patch(f"/api/crm/contacts/{Q1}", headers=H, json={"stage": "agendado", "quote_value": 900})
        check("desligado: orçamento não dispara", await events(Q1) == [] and r.json()["auto_events"] == [])
        r = await http.put(f"/api/crm/numbers/{L}/close-events", headers=H,
                           json={"purchase": True, "mql": True, "mql_event": "QualifiedLead", "mql_on_quote": True})
        check("liga o MQL no orçamento", r.json()["mql_on_quote"] is True, r.text)
        r = await http.patch(f"/api/crm/contacts/{Q2}", headers=H, json={"stage": "agendado", "quote_value": 1200})
        check("ligado: orçamento dispara o MQL", await events(Q2) == [("QualifiedLead", None, "etapa", False)]
              and [e["event_name"] for e in r.json()["auto_events"]] == ["QualifiedLead"], await events(Q2))
        await http.patch(f"/api/crm/contacts/{Q2}", headers=H, json={"stage": "conversando"})
        await http.patch(f"/api/crm/contacts/{Q2}", headers=H, json={"stage": "agendado"})
        check("voltar ao orçamento não repete", len(await events(Q2)) == 1)
        r = await http.patch(f"/api/crm/contacts/{Q2}", headers=H, json={"stage": "fechado", "deal_value": 1500})
        check("fechar depois: só o Purchase (MQL já saiu)",
              [e[0] for e in await events(Q2)] == ["QualifiedLead", "Purchase"], await events(Q2))
        await http.put(f"/api/crm/numbers/{L}/close-events", headers=H,
                       json={"purchase": True, "mql": True, "mql_event": "QualifiedLead", "mql_on_quote": False})

        print("data da venda")
        async with SessionLocal() as s:
            e = Contact(wa_id="5531900000009", wa_number_id=L, utm={}, stage="agendado")
            s.add(e)
            await s.commit()
            E = e.id
        r = await http.patch(f"/api/crm/contacts/{E}", headers=H,
                             json={"stage": "fechado", "deal_value": 500, "closed_on": "2026-12-01"})
        check("grava a data informada", r.status_code == 200
              and r.json()["milestones"]["fechado"].startswith("2026-12-01"), r.json().get("milestones"))
        r = await http.patch(f"/api/crm/contacts/{E}", headers=H, json={"closed_on": "2099-01-01"})
        check("recusa data no futuro", r.status_code == 400)
        r = await http.patch(f"/api/crm/contacts/{E}", headers=H, json={"stage": "fechado", "closed_on": "2026-11-28"})
        check("corrige a data depois", r.json()["milestones"]["fechado"].startswith("2026-11-28"), r.json()["milestones"])

        print("configuração da linha")
        r = await http.put(f"/api/crm/numbers/{L}/close-events", headers=H,
                           json={"purchase": True, "mql": True, "mql_event": "MQL"})
        check("troca o nome do evento de MQL", r.status_code == 200 and r.json()["mql_event"] == "MQL", r.text)
        r = await http.put(f"/api/crm/numbers/{L}/close-events", headers=H,
                           json={"purchase": True, "mql": True, "mql_event": "MQL com espaço"})
        check("recusa nome inválido", r.status_code == 400)
        await http.put(f"/api/crm/numbers/{L}/close-events", headers=H,
                       json={"purchase": False, "mql": False, "mql_event": "MQL"})
        r = await http.patch(f"/api/crm/contacts/{D}", headers=H, json={"stage": "fechado", "deal_value": 100})
        check("desligado: não dispara", await events(D) == [] and r.json()["auto_events"] == [])
        await http.put(f"/api/crm/numbers/{L}/close-events", headers=H,
                       json={"purchase": False, "mql": True, "mql_event": "MQL"})
        await http.patch(f"/api/crm/contacts/{D}", headers=H, json={"stage": "agendado"})
        await http.patch(f"/api/crm/contacts/{D}", headers=H, json={"stage": "fechado", "deal_value": 100})
        check("só MQL ligado: sai com o nome escolhido", [e[0] for e in await events(D)] == ["MQL"], await events(D))

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
