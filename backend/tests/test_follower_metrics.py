"""Campanhas de seguidores: periodo, agregacao e a rota (sem Meta de verdade).

    cd backend && ./.venv/bin/python tests/test_follower_metrics.py
"""
import asyncio, os, pathlib, sys, tempfile
from datetime import date

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'fm.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

from httpx import ASGITransport, AsyncClient

from app import auth, follower_metrics as fm
from app.db import SessionLocal, init_db
from app.main import app
from app.models import WaNumber

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1
        print("FALHOU:", label, extra)


# --- periodo -----------------------------------------------------------------
s, e = fm.period(None, None, today=date(2026, 12, 29))
check("padrao 30 dias", (s, e) == (date(2026, 11, 30), date(2026, 12, 29)), (s, e))
s, e = fm.period("2026-12-10", "2026-12-01")
check("datas invertidas trocam", (s, e) == (date(2026, 12, 1), date(2026, 12, 10)))
for bad in (("x", None), ("2024-01-01", "2026-01-01")):
    try:
        fm.period(*bad)
        check(f"recusa {bad}", False)
    except fm.FollowerError:
        check(f"recusa {bad}", True)

# --- agregacao ---------------------------------------------------------------
rows = [
    {"date_start": "2026-12-01", "campaign_id": "c1", "campaign_name": "Seguidores", "adset_id": "a1",
     "adset_name": "IG", "optimization_goal": "PROFILE_VISIT", "spend": "10", "impressions": "1000",
     "instagram_profile_visits": "40", "instagram_profile_follow": "4"},
    {"date_start": "2026-12-02", "campaign_id": "c1", "campaign_name": "Seguidores", "adset_id": "a2",
     "adset_name": "IG 2", "optimization_goal": "VISIT_INSTAGRAM_PROFILE", "spend": "20", "impressions": "3000",
     "instagram_profile_visits": "60", "instagram_profile_follow": "6",
     "actions": [{"action_type": "like", "value": "3"}, {"action_type": "post_reaction", "value": "9"}]},
    {"date_start": "2026-12-02", "campaign_id": "c2", "campaign_name": "Vendas", "adset_id": "a3",
     "optimization_goal": "CONVERSATIONS", "spend": "50", "impressions": "5000"},
]
out = fm.aggregate(rows, date(2026, 12, 1), date(2026, 12, 3))
t = out["totals"]
check("gasto total", t["spend"] == 80, t)
check("visitas e seguidores", (t["visits"], t["follows"], t["page_likes"]) == (100, 10, 3), t)
check("custo por visita", t["cost_per_visit"] == 0.8, t)
check("custo por seguidor", t["cost_per_follow"] == 8, t)
check("serie tem todos os dias (inclusive vazio)", [d["date"] for d in out["daily"]] == ["2026-12-01", "2026-12-02", "2026-12-03"])
check("dia sem gasto zerado", out["daily"][2]["spend"] == 0 and out["daily"][2]["cost_per_follow"] is None)
c1 = next(c for c in out["campaigns"] if c["id"] == "c1")
check("campanha soma conjuntos", (c1["spend"], c1["follows"], len(c1["adsets"])) == (30, 10, 2), c1)
check("campanha marcada como de seguidores", c1["follower_goal"] and c1["cost_per_follow"] == 3)
c2 = next(c for c in out["campaigns"] if c["id"] == "c2")
check("venda nao e de seguidores, sem custo por seguidor", not c2["follower_goal"] and c2["cost_per_follow"] is None)
check("ordem por gasto", out["campaigns"][0]["id"] == "c2")
check("token da linha: ads > capi > conexao",
      fm.line_token({"meta_ads_token": "A", "meta_capi_token": "B"}, "C") == "A"
      and fm.line_token({"meta_capi_token": "B"}, "C") == "B" and fm.line_token({}, "C") == "C"
      and fm.line_token({}, None) == "")


# --- rota ---------------------------------------------------------------------
async def main():
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        sem = WaNumber(label="sem-token", phone_number_id="evo:s", channel="evolution", evo_instance="s", webhook_token="ts", overrides={})
        com = WaNumber(label="com-token", phone_number_id="evo:c", channel="evolution", evo_instance="c", webhook_token="tc", overrides={"meta_ads_token": "EAAteste"})
        s.add_all([sem, com])
        await s.commit()
        sem_id, com_id = sem.id, com.id

    calls = []

    accs = [{"id": "act_1", "name": "Conta", "currency": "BRL", "active": True}]

    async def fake_accounts(cfg, token):
        calls.append(("acc", token))
        return list(accs)

    async def fake_insights(cfg, token, account_id, start, end, all_campaigns):
        calls.append(("ins", account_id, all_campaigns))
        return [dict(r) for r in rows if all_campaigns or r["optimization_goal"] in fm.GOALS]

    fm.accounts, fm.insights = fake_accounts, fake_insights

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        r = await c.get(f"/api/meta/lines/{com_id}/followers")
        check("sem login 401", r.status_code == 401)
        r = await c.get(f"/api/meta/lines/{sem_id}/followers", headers=h)
        check("linha sem token 400", r.status_code == 400 and "token" in r.json()["detail"], r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers?since=2026-12-01&until=2026-12-03", headers=h)
        body = r.json()
        check("rota ok", r.status_code == 200, r.text)
        check("so campanha de seguidores por padrao", [x["id"] for x in body["campaigns"]] == ["c1"], body.get("campaigns"))
        check("usa o token da propria linha", ("acc", "EAAteste") in calls)
        check("moeda e conta", body["currency"] == "BRL" and body["campaigns"][0]["account_id"] == "act_1")
        n = len(calls)
        await c.get(f"/api/meta/lines/{com_id}/followers?since=2026-12-01&until=2026-12-03", headers=h)
        check("cache evita nova chamada", len(calls) == n)
        r = await c.get(f"/api/meta/lines/{com_id}/followers?since=2026-12-01&until=2026-12-03&all=1&refresh=1", headers=h)
        check("todas as campanhas", len(r.json()["campaigns"]) == 2, r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers?account=act_9", headers=h)
        check("conta de fora recusada", r.status_code == 400, r.text)
        r = await c.get("/api/meta/lines/9999/followers", headers=h)
        check("linha inexistente 404", r.status_code == 404)

        # token que enxerga conta de outro cliente
        accs.append({"id": "act_2", "name": "Outro cliente", "currency": "BRL", "active": True})
        fm._cache.clear()
        r = await c.post("/api/auth/users", headers=h, json={"username": "operador", "password": "op-senha-forte-1",
                                                             "role": "user", "number_ids": [com_id]})
        check("cria operador", r.status_code == 201, r.text)
        r = await c.post("/api/auth/login", json={"username": "operador", "password": "op-senha-forte-1"})
        op = {"Authorization": f"Bearer {r.json()['access_token']}"}
        r = await c.get(f"/api/meta/lines/{com_id}/followers", headers=op)
        check("operador: varias contas sem conta fixada = 400", r.status_code == 400 and "administrador" in r.json()["detail"], r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers", headers=h)
        check("admin ve as duas contas", r.status_code == 200 and len(r.json()["accounts"]) == 2 and r.json()["can_choose"])
        r = await c.put(f"/api/meta/lines/{com_id}/followers/account", headers=op, json={"account_id": "act_1"})
        check("operador nao fixa conta", r.status_code == 403)
        r = await c.put(f"/api/meta/lines/{com_id}/followers/account", headers=h, json={"account_id": "act_9"})
        check("fixar conta fora do token = 400", r.status_code == 400, r.text)
        r = await c.put(f"/api/meta/lines/{com_id}/followers/account", headers=h, json={"account_id": "act_1"})
        check("admin fixa act_1", r.status_code == 200 and r.json()["account_id"] == "act_1", r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers", headers=op)
        b = r.json()
        check("operador so ve a conta fixada", r.status_code == 200 and [a["id"] for a in b["accounts"]] == ["act_1"]
              and b["account"] == "act_1" and not b["can_choose"], r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers?account=act_2", headers=op)
        check("operador nao pede a outra conta", r.status_code == 400, r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers?account=act_2", headers=h)
        check("admin pode olhar a outra", r.status_code == 200 and r.json()["account"] == "act_2")
        r = await c.get(f"/api/meta/lines/{com_id}/followers", headers=h)
        check("admin abre na conta fixada", r.json()["account"] == "act_1" and r.json()["fixed_account"] == "act_1")
        # a conta fixada some do token e sobra so uma (de outro cliente)
        accs[:] = [{"id": "act_2", "name": "Outro cliente", "currency": "BRL", "active": True}]
        fm._cache.clear()
        r = await c.get(f"/api/meta/lines/{com_id}/followers", headers=op)
        check("fixada sumiu: operador nao cai na outra conta", r.status_code == 400, r.text)
        r = await c.get(f"/api/meta/lines/{com_id}/followers", headers=h)
        check("fixada sumiu: admin ve para escolher", r.status_code == 200 and r.json()["fixed_account"] is None)
        r = await c.put(f"/api/meta/lines/{com_id}/followers/account", headers=h, json={"account_id": None})
        check("soltar a conta", r.status_code == 200 and r.json()["account_id"] is None)
        async with SessionLocal() as s:
            n = await s.get(WaNumber, com_id)
            check("token continua salvo", n.overrides.get("meta_ads_token") == "EAAteste")

    # visible_accounts puro
    a1, a2 = {"id": "a1"}, {"id": "a2"}
    check("uma conta so: todos veem", fm.visible_accounts([a1], None, False) == [a1])
    check("fixada some do token: nada", fm.visible_accounts([a2], "a1", False) == [])
    check("fixada some, sobra uma: nada", fm.visible_accounts([a2], "a1", False) == [] and fm.visible_accounts([a2], None, False) == [a2])


asyncio.run(main())
print(f"{ok} ok, {fail} falhas")
sys.exit(1 if fail else 0)
