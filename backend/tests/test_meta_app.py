"""App da Meta por linha (App ID + chave secreta): appsecret_proof na CAPI e
nos anuncios, conferencia dos tokens e troca por token de longa duracao. Sem rede:

    cd backend && ./.venv/bin/python tests/test_meta_app.py
"""
import asyncio, hashlib, hmac, os, pathlib, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'meta_app.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

import httpx
from httpx import ASGITransport, AsyncClient

from app import auth
from app.db import SessionLocal, init_db
from app.main import app
from app.models import WaNumber
from app.services import meta_ads, meta_app, meta_capi

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


APP_ID, SECRET = "111222333", "segredo-do-app"
SYS_TOKEN = "EAAsistema"          # usuario do sistema do app do cliente
OTHER_TOKEN = "EAAoutroapp"       # gerado no Events Manager: outro app
SHORT_TOKEN = "EAAcurto"          # pessoa, expira em 1h
LONG_TOKEN = "EAAlongo"

graph_calls: list[tuple[str, str, dict]] = []


def proof_of(token):
    return hmac.new(SECRET.encode(), token.encode(), hashlib.sha256).hexdigest()


def fake_graph(request: httpx.Request) -> httpx.Response:
    params = dict(request.url.params)
    path = request.url.path.split("/", 2)[-1]  # tira /v21.0/
    graph_calls.append((request.method, path, params))
    token = params.get("access_token", "")
    # a Meta confere a prova com a chave do app DONO do token
    if "appsecret_proof" in params and (token == OTHER_TOKEN or params["appsecret_proof"] != proof_of(token)):
        return httpx.Response(400, json={"error": {"message": "Invalid appsecret_proof provided in the API argument", "code": 100}})
    if path == APP_ID:
        if token != f"{APP_ID}|{SECRET}":
            return httpx.Response(400, json={"error": {"message": "Error validating client secret.", "code": 1}})
        return httpx.Response(200, json={"id": APP_ID, "name": "App Clínica"})
    if path == "debug_token":
        t = params["input_token"]
        data = {
            SYS_TOKEN: {"is_valid": True, "app_id": APP_ID, "application": "App Clínica", "type": "SYSTEM_USER",
                        "expires_at": 0, "scopes": ["ads_read", "ads_management", "business_management"]},
            OTHER_TOKEN: {"is_valid": True, "app_id": "999", "type": "SYSTEM_USER", "expires_at": 0, "scopes": []},
            SHORT_TOKEN: {"is_valid": True, "app_id": APP_ID, "type": "USER",
                          "expires_at": int(time.time()) + 3600, "scopes": ["ads_read"]},
            LONG_TOKEN: {"is_valid": True, "app_id": APP_ID, "type": "USER",
                         "expires_at": int(time.time()) + 60 * 86400, "scopes": ["ads_read"]},
        }.get(t, {"is_valid": False, "error": {"message": "Session has expired"}})
        return httpx.Response(200, json={"data": data})
    if path == "oauth/access_token":
        return httpx.Response(200, json={"access_token": LONG_TOKEN, "expires_in": 5184000})
    if path == "555000111":
        return httpx.Response(200, json={"id": "555000111", "name": "Pixel Clínica"})
    if path == "555000111/events":
        return httpx.Response(200, json={"events_received": 1})
    if path == "AD1":
        return httpx.Response(200, json={"name": "Anúncio", "campaign": {"id": "C1", "name": "Camp", "objective": "OUTCOME_LEADS"}})
    return httpx.Response(404, json={"error": {"message": f"rota {path}", "code": 803}})


_RealClient = httpx.AsyncClient


class FakeClient(_RealClient):
    def __init__(self, *a, **kw):
        kw["transport"] = httpx.MockTransport(fake_graph)
        super().__init__(*a, **kw)


def last(path):
    return [c for c in graph_calls if c[1] == path]


async def unit():
    print("appsecret_proof")
    cfg = {"meta_app_id": APP_ID, "meta_app_secret": SECRET, "meta_dataset_id": "555000111", "meta_capi_token": SYS_TOKEN}
    check("prova = HMAC-SHA256(token, chave)", meta_app.proof(SYS_TOKEN, SECRET) == proof_of(SYS_TOKEN))
    check("sem chave: sem prova", meta_app.proof_params({}, SYS_TOKEN) == {})

    graph_calls.clear()
    status, body = await meta_capi.send(cfg, {"data": []})
    calls = last("555000111/events")
    check("CAPI vai com a prova do token", status == 200 and len(calls) == 1
          and calls[0][2].get("appsecret_proof") == proof_of(SYS_TOKEN), calls)

    graph_calls.clear()
    status, body = await meta_capi.send({**cfg, "meta_capi_token": OTHER_TOKEN}, {"data": []})
    calls = last("555000111/events")
    check("token de outro app: refaz sem a prova e envia", status == 200 and len(calls) == 2
          and "appsecret_proof" not in calls[1][2], calls)

    graph_calls.clear()
    status, body = await meta_capi.send({"meta_dataset_id": "555000111", "meta_capi_token": SYS_TOKEN}, {"data": []})
    check("linha sem app: igual a antes", status == 200 and "appsecret_proof" not in last("555000111/events")[0][2])

    graph_calls.clear()
    ad = await meta_ads.fetch_ad({**cfg, "meta_ads_token": SYS_TOKEN}, "AD1")
    check("anúncios com a prova", ad["campaign_name"] == "Camp"
          and last("AD1")[0][2].get("appsecret_proof") == proof_of(SYS_TOKEN), last("AD1"))

    print("diagnóstico")
    r = await meta_app.check({**cfg, "meta_ads_token": SYS_TOKEN})
    check("app conferido pelo nome", r["app"] == {"ok": True, "id": APP_ID, "name": "App Clínica"}, r["app"])
    capi, ads = r["tokens"]
    check("token do usuário do sistema: ok, do mesmo app, não expira",
          capi["ok"] and capi["same_app"] and capi["type"] == "SYSTEM_USER" and capi["expires_at"] is None, capi)
    check("mesmo token nos dois campos não consulta duas vezes", ads.get("same_as_capi") and ads["ok"])
    check("Pixel alcançado", r["pixel"] == {"ok": True, "id": "555000111", "name": "Pixel Clínica", "last_fired_time": None}, r["pixel"])

    r = await meta_app.check({**cfg, "meta_capi_token": "EAAvencido", "meta_ads_token": OTHER_TOKEN})
    capi, ads = r["tokens"]
    check("token vencido aparece com o motivo", not capi["ok"] and "Session has expired" in capi["problems"][0], capi)
    check("token sem ads_read: falta a permissão", not ads["ok"] and not ads["same_app"]
          and ads["missing_scopes"] == ["ads_read", "ads_management"], ads)

    r = await meta_app.check({**cfg, "meta_app_secret": "errada"})
    check("chave errada: para no app", r["app"]["ok"] is False and "client secret" in r["app"]["error"]
          and r["tokens"] == [], r)

    graph_calls.clear()
    r = await meta_app.check({**cfg, "meta_dataset_id": "../me"})
    check("Pixel ID não numérico não vai para a Graph", r["pixel"]["ok"] is False
          and not any("me" == c[1] or ".." in c[1] for c in graph_calls), r["pixel"])

    r = await meta_app.check({**cfg, "meta_capi_token": SHORT_TOKEN})
    check("token de pessoa curto: pode estender", r["tokens"][0]["can_extend"], r["tokens"][0])


async def main():
    httpx.AsyncClient = FakeClient
    await unit()
    httpx.AsyncClient = _RealClient

    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        n = WaNumber(label="Clínica", phone_number_id="evo:c", channel="evolution", evo_instance="c", webhook_token="t")
        s.add(n)
        await s.commit()
        NID = n.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("tela de rastreamento")
        r = await http.post(f"/api/evolution/instances/{NID}/meta-app/check", headers=H, json={})
        check("sem app salvo -> 400", r.status_code == 400, r.status_code)
        r = await http.patch(f"/api/evolution/instances/{NID}", headers=H, json={"meta_app_id": "abc"})
        check("App ID não numérico -> 400", r.status_code == 400, r.text)
        r = await http.patch(f"/api/evolution/instances/{NID}", headers=H, json={
            "meta_app_id": APP_ID, "meta_app_secret": SECRET, "meta_dataset_id": "555000111", "meta_capi_token": SHORT_TOKEN})
        d = r.json()
        check("salva o app; a chave não volta em claro", r.status_code == 200 and d["meta_app_id"] == APP_ID
              and d["meta_app_secret__set"] and d["meta_app_secret__hint"] == "...-app"
              and SECRET not in r.text, r.text[:300])
        r = await http.patch(f"/api/evolution/instances/{NID}", headers=H, json={"meta_app_secret": ""})
        check("chave em branco mantém a atual", r.json()["meta_app_secret__set"])

        httpx.AsyncClient = FakeClient
        try:
            r = await http.post(f"/api/evolution/instances/{NID}/meta-app/check", headers=H, json={})
            check("verificar pela tela", r.status_code == 200 and r.json()["tokens"][0]["can_extend"]
                  and r.json()["extended"] == [], r.text[:300])
            r = await http.post(f"/api/evolution/instances/{NID}/meta-app/check", headers=H, json={"extend": True})
            body = r.json()
            check("estender troca e grava o token de 60 dias", body["extended"] == ["meta_capi_token"]
                  and not body["tokens"][0]["can_extend"] and body["tokens"][0]["type"] == "USER", body)
        finally:
            httpx.AsyncClient = _RealClient
        async with SessionLocal() as s:
            row = await s.get(WaNumber, NID)
            check("token novo salvo na linha", row.overrides["meta_capi_token"] == LONG_TOKEN, row.overrides)

        # token global (de outro cliente/admin) nunca passa pelo app da linha
        from app import settings_store
        async with SessionLocal() as s:
            await settings_store.save(s, {"meta_ads_token": "EAAglobal"})
        httpx.AsyncClient = FakeClient
        graph_calls.clear()
        try:
            r = await http.post(f"/api/evolution/instances/{NID}/meta-app/check", headers=H, json={})
        finally:
            httpx.AsyncClient = _RealClient
        ads = r.json()["tokens"][1]
        check("token global não é inspecionado pela linha", ads["set"] is False
              and all(c[2].get("input_token") != "EAAglobal" for c in graph_calls), ads)

        r = await http.post(f"/api/evolution/instances/{NID}/meta-app/check", json={})
        check("sem login -> 401", r.status_code == 401, r.status_code)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
