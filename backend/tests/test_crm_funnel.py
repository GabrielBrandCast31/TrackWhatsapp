"""Funil do kanban por linha (predefinicoes + nomes proprios). Sem rede:

    cd backend && ./.venv/bin/python tests/test_crm_funnel.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'funnel.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

from httpx import ASGITransport, AsyncClient

from app import auth
from app.db import SessionLocal, init_db
from app.main import app
from app import funnel
from app.models import Contact, WaNumber

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


async def main():
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        a = WaNumber(label="Clínica", phone_number_id="evo:a", channel="evolution", evo_instance="a",
                     webhook_token="a", overrides={"meta_dataset_id": "555"})
        b = WaNumber(label="Leiloeiro", phone_number_id="123", channel="cloud", webhook_token="b")
        s.add_all([a, b])
        await s.commit()
        A, B = a.id, b.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        d = (await http.get(f"/api/crm/numbers/{A}/funnel", headers=H)).json()
        check("sem escolha: padrão clínica", d["preset"] == "clinica" and d["labels"]["agendado"] == "Agendado"
              and d["hidden"] == [], d)
        check("lista as predefinições", {"imobiliaria", "leilao", "vendas", "simples"} <= {p["id"] for p in d["presets"]})

        r = await http.put(f"/api/crm/numbers/{B}/funnel", headers=H, json={"preset": "leilao"})
        d = r.json()
        check("escolhe leilão", r.status_code == 200 and d["preset"] == "leilao" and d["labels"]["fechado"] == "Arrematou", d)
        d = (await http.get(f"/api/crm/numbers/{A}/funnel", headers=H)).json()
        check("cada cliente tem o seu: a outra linha não muda", d["preset"] == "clinica", d)

        r = await http.put(f"/api/crm/numbers/{A}/funnel", headers=H, json={
            "preset": "personalizado", "labels": {"agendado": "  Consulta marcada "}, "hidden": ["compareceu"]})
        d = r.json()
        check("personalizado: nome próprio e etapa escondida", d["labels"]["agendado"] == "Consulta marcada"
              and d["hidden"] == ["compareceu"], d)
        async with SessionLocal() as s:
            row = await s.get(WaNumber, A)
            check("não mexe no rastreamento da linha", row.overrides["meta_dataset_id"] == "555", row.overrides)

        r = await http.put(f"/api/crm/numbers/{A}/funnel", headers=H, json={"preset": "vendas", "hidden": ["fechado"]})
        check("não esconde Fechado", r.status_code == 400, r.text)
        r = await http.put(f"/api/crm/numbers/{A}/funnel", headers=H, json={"preset": "vendas", "labels": {"mql": " "}})
        check("nome vazio -> 400", r.status_code == 400, r.text)
        r = await http.put(f"/api/crm/numbers/{A}/funnel", headers=H, json={"preset": "xyz"})
        check("predefinição desconhecida -> 400", r.status_code == 400, r.text)
        r = await http.put(f"/api/crm/numbers/{A}/funnel", headers=H, json={"preset": "vendas"})
        check("trocar de predefinição volta aos nomes dela", r.json()["labels"]["agendado"] == "Proposta enviada"
              and r.json()["hidden"] == ["compareceu"], r.json())

        d = r.json()
        check("Follow-up em todas as predefinições", all(p["labels"].get("followup") for p in d["presets"]), d["presets"])
        r = await http.put(f"/api/crm/numbers/{A}/funnel", headers=H, json={"preset": "vendas", "hidden": ["followup"]})
        check("Follow-up pode ser escondido", r.status_code == 200 and "followup" in r.json()["hidden"], r.text)

        # mover para follow-up guarda as etapas alcançadas
        async with SessionLocal() as s:
            c = Contact(wa_id="5531900000077", wa_number_id=A)
            s.add(c)
            await s.commit()
            CID = c.id
        await http.patch(f"/api/crm/contacts/{CID}", headers=H, json={"stage": "agendado"})
        r = await http.patch(f"/api/crm/contacts/{CID}", headers=H, json={"stage": "followup"})
        check("move para Follow-up", r.status_code == 200, r.text)
        async with SessionLocal() as s:
            c = await s.get(Contact, CID)
            check("Follow-up mantém os marcos (agendado continua contado)", c.stage == "followup"
                  and c.scheduled_at is not None and c.mql_at is not None, (c.stage, c.scheduled_at))
            check("automático abaixo do alcançado não puxa para trás", not funnel.advance(c, "mql", "ai")
                  and c.stage == "followup")
            check("automático acima tira do Follow-up", funnel.advance(c, "fechado", "rule") and c.stage == "fechado")
        pipe = (await http.get(f"/api/crm/pipeline?number_id={A}", headers=H)).json()
        check("contador do kanban tem Follow-up", "followup" in pipe["stages"], pipe.get("stages"))
        att = await http.get("/api/attendance/funnel", headers=H)
        check("relatório de atendimento com lead em Follow-up não quebra", att.status_code == 200, att.text[:200])

        r = await http.get(f"/api/crm/numbers/{A}/funnel")
        check("sem login -> 401", r.status_code == 401)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
