"""Seletor do topo com todas as linhas (Evolution + Cloud API) e rastreamento
da linha Cloud pela aba Rastreamento. Sem rede:

    cd backend && ./.venv/bin/python tests/test_lines_picker.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'picker.db'}"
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
        evo = WaNumber(label="Evo", phone_number_id="evo:e", channel="evolution", evo_instance="e", webhook_token="t")
        cloud = WaNumber(label="Oficial", phone_number_id="1098765", channel="cloud", access_token="EAAc",
                         business_account_id="4455", display_phone_number="+55 31 3333-0000")
        s.add_all([evo, cloud])
        await s.commit()
        EVO, CLOUD = evo.id, cloud.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        rows = (await http.get("/api/evolution/instances", headers=H)).json()
        check("lista da Evolution continua só Evolution", [r["id"] for r in rows] == [EVO], rows)
        rows = (await http.get("/api/evolution/instances", params={"all": "true"}, headers=H)).json()
        by = {r["id"]: r for r in rows}
        check("seletor traz as duas", set(by) == {EVO, CLOUD}, rows)
        check("linha Cloud marcada e conectada", by[CLOUD]["channel"] == "cloud" and by[CLOUD]["state"] == "connected"
              and by[CLOUD]["meta_business_account_id"] == "4455", by[CLOUD])

        r = await http.patch(f"/api/evolution/instances/{CLOUD}", headers=H,
                             json={"meta_dataset_id": "555", "meta_capi_token": "EAAx", "meta_app_id": "123"})
        check("Rastreamento salva Pixel/token na linha Cloud", r.status_code == 200
              and r.json()["meta_dataset_id"] == "555" and r.json()["meta_capi_token__set"], r.text[:300])
        r = await http.patch(f"/api/evolution/instances/{CLOUD}", headers=H, json={"instance": "x", "api_key": "k"})
        check("credencial de Evolution numa linha Cloud -> 400", r.status_code == 400, r.text)
        async with SessionLocal() as s:
            row = await s.get(WaNumber, CLOUD)
            check("conexão Cloud intacta", row.access_token == "EAAc" and row.phone_number_id == "1098765"
                  and row.evo_instance is None)

        r = await http.get(f"/api/evolution/instances/{CLOUD}/meta-test/leads", headers=H)
        check("teste rápido abre na linha Cloud", r.status_code == 200, r.text)
        r = await http.post(f"/api/evolution/instances/{CLOUD}/meta-test", headers=H, json={"event_name": "Lead"})
        check("teste sem código explica (não 404)", r.status_code == 400 and "Testar eventos" in r.json()["detail"], r.text)
        r = await http.post(f"/api/evolution/instances/{CLOUD}/connect", headers=H)
        check("ações da Evolution seguem fechadas para a Cloud", r.status_code == 404, r.status_code)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
