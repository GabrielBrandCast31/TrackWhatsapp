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
from app.models import WaNumber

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

        r = await http.get(f"/api/crm/numbers/{A}/funnel")
        check("sem login -> 401", r.status_code == 401)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
