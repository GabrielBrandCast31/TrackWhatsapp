"""CRM: foto/audio das conversas e busca (palavra-chave em todas as campanhas e
por IA). Sem rede:

    cd backend && ./.venv/bin/python tests/test_crm_media_search.py
"""
import asyncio, base64, json, os, pathlib, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'crm_ms.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"
os.environ["GEMINI_API_KEY"] = ""

from httpx import ASGITransport, AsyncClient

from app import auth, crm_search, form_ai
from app import media as media_service
from app.db import SessionLocal, init_db
from app.main import app
from app.models import Contact, Message, WaNumber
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


NOW = datetime.now(timezone.utc)

IMG_RAW = {
    "key": {"id": "IMG1", "remoteJid": "5531999990001@s.whatsapp.net", "fromMe": False},
    "messageType": "imageMessage",
    "message": {"imageMessage": {"mimetype": "image/jpeg", "caption": "foto do sorriso",
                                 "jpegThumbnail": "QUJD", "mediaKey": "xx"}},
}
AUDIO_RAW = {
    "key": {"id": "AUD1", "remoteJid": "5531999990001@s.whatsapp.net", "fromMe": False},
    "messageType": "audioMessage",
    "message": {"audioMessage": {"mimetype": "audio/ogg; codecs=opus", "seconds": 7, "ptt": True}},
}


def unit():
    print("envelope da mídia")
    i = media_service.info("imageMessage", IMG_RAW)
    check("imagem: tipo, legenda e miniatura", i and i["kind"] == "image" and i["caption"] == "foto do sorriso"
          and i["thumb"] == "QUJD", i)
    a = media_service.info("audioMessage", AUDIO_RAW)
    check("áudio de voz com duração", a and a["kind"] == "audio" and a["seconds"] == 7 and a["voice"], a)
    eph = {"message": {"ephemeralMessage": {"message": {"audioMessage": {"seconds": 3}}}}}
    check("mensagem temporária abre o embrulho", (media_service.info(None, eph) or {}).get("kind") == "audio")
    cloud = {"type": "image", "image": {"id": "MID", "mime_type": "image/png"}}
    check("Cloud API", (media_service.info("image", cloud) or {}).get("mimetype") == "image/png")
    check("texto não é mídia", media_service.info("conversation", {"message": {"conversation": "oi"}}) is None)

    print("busca")
    check("sem acento e minúsculo", crm_search.fold("ORÇAMENTO Já") == "orcamento ja")
    s = crm_search.snippet("x " * 200 + "quero o orçamento do implante " + "y " * 200, "orcamento")
    check("trecho em volta do termo", "orçamento" in s and s.startswith("…") and len(s) < 150, s)
    check("palavras da pergunta sem as de ligação",
          crm_search.words_of("quem pediu orçamento de implante?") == ["orçamento", "implante"])


async def main():
    unit()
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        a = WaNumber(label="Clínica A", phone_number_id="evo:a", channel="evolution", evo_instance="a",
                     webhook_token="ta", evo_base_url="http://evo", evo_api_key="k")
        b = WaNumber(label="Clínica B", phone_number_id="evo:b", channel="evolution", evo_instance="b", webhook_token="tb")
        s.add_all([a, b])
        await s.flush()
        ana = Contact(wa_id="5531999990001", name="Ana Souza", wa_number_id=a.id, source_id="AD1",
                      last_message_at=NOW)
        bia = Contact(wa_id="5531999990002", name="Bia", wa_number_id=a.id, source_id="AD2",
                      last_message_at=NOW - timedelta(hours=1))
        caio = Contact(wa_id="5531999990003", name="Caio", wa_number_id=b.id, last_message_at=NOW)
        s.add_all([ana, bia, caio])
        await s.flush()
        s.add_all([
            Message(contact_id=ana.id, direction="in", msg_type="conversation", body="Qual o valor do Orçamento?",
                    raw={}, sent_at=NOW - timedelta(minutes=30)),
            Message(contact_id=ana.id, direction="in", msg_type="imageMessage", body="foto do sorriso",
                    raw=IMG_RAW, sent_at=NOW - timedelta(minutes=20)),
            Message(contact_id=ana.id, direction="in", msg_type="audioMessage", body="[audioMessage]",
                    raw=AUDIO_RAW, sent_at=NOW - timedelta(minutes=10)),
            Message(contact_id=bia.id, direction="in", msg_type="conversation", body="quanto custa o implante? orcamento",
                    raw={}, sent_at=NOW - timedelta(hours=1)),
            Message(contact_id=caio.id, direction="in", msg_type="conversation", body="orçamento pra mim também",
                    raw={}, sent_at=NOW),
        ])
        await s.commit()
        A, B, ANA, BIA, CAIO = a.id, b.id, ana.id, bia.id, caio.id

    calls = []

    async def fake_request(cfg, method, path, json=None, **kw):
        calls.append((path, json))
        if "message" not in json["message"]:
            return {"base64": base64.b64encode(b"OGGDATA").decode(), "mimetype": "audio/ogg; codecs=opus"}
        if json["message"]["key"]["id"] == "IMG1":
            # mediaKey num formato que a Evolution nao decifra: cai para a busca pela chave
            raise evolution.EvolutionError("HTTP 500: Bad decrypt")
        return {"base64": base64.b64encode(b"OGGDATA").decode(), "mimetype": "audio/ogg; codecs=opus"}

    evolution._request = fake_request

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("mídia no CRM")
        d = (await http.get(f"/api/crm/contacts/{ANA}", headers=H)).json()
        kinds = [(m["media"] or {}).get("kind") for m in d["messages"]]
        check("detalhe traz o envelope da mídia", kinds == [None, "image", "audio"], kinds)
        aud = d["messages"][2]["id"]
        r = await http.get(f"/api/crm/messages/{aud}/media", headers=H)
        check("arquivo do áudio", r.status_code == 200 and r.content == b"OGGDATA"
              and r.headers["content-type"].startswith("audio/ogg"), (r.status_code, r.text[:200]))
        check("pede à Evolution com a mensagem inteira (mediaKey)",
              calls and calls[0][0] == "/chat/getBase64FromMediaMessage/a"
              and calls[0][1]["message"]["message"] == AUDIO_RAW["message"], calls)
        check("servido sem execução", r.headers.get("x-content-type-options") == "nosniff"
              and "sandbox" in r.headers.get("content-security-policy", ""), dict(r.headers))
        await http.get(f"/api/crm/messages/{aud}/media", headers=H)
        check("segunda vez sai do cache", len(calls) == 1, len(calls))
        check("html de quem mandou vira download genérico",
              media_service.safe_mime("text/html") == ("application/octet-stream", False)
              and media_service.safe_mime("image/svg+xml")[0] == "application/octet-stream"
              and media_service.safe_mime("audio/ogg; codecs=opus") == ("audio/ogg", True))
        calls.clear()
        r = await http.get(f"/api/crm/messages/{d['messages'][1]['id']}/media", headers=H)
        check("mensagem inteira falhou: tenta só pela chave", r.status_code == 200 and len(calls) == 2
              and calls[1][1] == {"message": {"key": IMG_RAW["key"]}, "convertToMp4": False}, calls)
        r = await http.get(f"/api/crm/messages/{d['messages'][0]['id']}/media", headers=H)
        check("texto não tem arquivo -> 422", r.status_code == 422, r.status_code)
        r = await http.get(f"/api/crm/messages/{aud}/media")
        check("sem login -> 401", r.status_code == 401, r.status_code)

        print("busca por palavra-chave")
        r = (await http.get("/api/crm/search", params={"q": "orcamento", "number_id": A}, headers=H)).json()
        ids = sorted({m["contact_id"] for m in r["messages"]})
        check("acha com e sem acento, nas duas campanhas da linha", ids == sorted([ANA, BIA]), r["messages"])
        check("não traz outra linha", CAIO not in ids)
        check("trecho com o termo", all("rçamento" in m["snippet"] or "rcamento" in m["snippet"] for m in r["messages"]))
        check("contatos das mensagens serializados", {c["id"] for c in r["message_contacts"]} == {ANA, BIA})
        r = (await http.get("/api/crm/search", params={"q": "orçamento"}, headers=H)).json()
        check("sem linha: todas as linhas do usuário", {m["contact_id"] for m in r["messages"]} == {ANA, BIA, CAIO}, r)
        r = (await http.get("/api/crm/search", params={"q": "souza"}, headers=H)).json()
        check("acha pelo nome", [c["id"] for c in r["contacts"]] == [ANA], r["contacts"])
        r = (await http.get("/api/crm/search", params={"q": "audioMessage"}, headers=H)).json()
        check("marcador de mídia não vira resultado", r["messages"] == [], r["messages"])

        foc = d["messages"][0]["id"]
        r = await http.get(f"/api/crm/contacts/{ANA}", params={"focus": foc}, headers=H)
        check("abrir pela busca (focus) funciona", r.status_code == 200 and any(m["id"] == foc for m in r.json()["messages"]))

        print("busca por IA")
        r = (await http.post("/api/crm/search/ai", headers=H, json={"question": "quem pediu orçamento?", "number_id": A})).json()
        check("sem IA: cai nas palavras da pergunta", r["source"] == "palavras"
              and {x["contact"]["id"] for x in r["results"]} == {ANA, BIA}, r)

        prompts = []

        async def fake_gen(prompt, system):
            prompts.append(prompt)
            if len(prompts) == 1:
                return json.dumps({"termos": ["quanto custa", "valor"], "dias": 7, "quem": "lead"})
            return json.dumps({"resposta": "2 leads perguntaram preço.", "resultados": [
                {"conversa": BIA, "motivo": "perguntou quanto custa o implante", "mensagens": [999999]},
                {"conversa": 424242, "motivo": "inventada"},
                {"conversa": ANA, "motivo": "pediu o valor"},
            ]})

        form_ai.is_available = lambda: True
        form_ai.generate_text = fake_gen
        r = (await http.post("/api/crm/search/ai", headers=H, json={"question": "quem quer saber o preço?", "number_id": A})).json()
        check("IA: resposta e ordem da IA", r["source"] == "ia" and r["answer"] == "2 leads perguntaram preço."
              and [x["contact"]["id"] for x in r["results"]] == [BIA, ANA], r)
        check("IA: conversa inventada é descartada", all(x["contact"]["id"] != 424242 for x in r["results"]))
        check("IA: termos da IA + da pergunta", "quanto custa" in r["terms"] and "preço" in r["terms"], r["terms"])
        check("IA: lê só candidatas da linha", "Caio" not in prompts[1] and "Bia" in prompts[1], prompts[1][:400])
        check("IA: mensagem inventada não vira prova", all(m["id"] != 999999 for m in r["results"][0]["messages"])
              and r["results"][0]["messages"], r["results"][0])

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
