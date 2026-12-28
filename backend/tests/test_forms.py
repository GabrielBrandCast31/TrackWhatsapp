"""Formulario de captacao: painel por linha, pagina publica, resposta -> lead
no CRM com a jornada ligada. Sem rede (a IA cai no modelo do metodo):

    cd backend && ./.venv/bin/python tests/test_forms.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'forms.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"
os.environ["GEMINI_API_KEY"] = ""

from httpx import ASGITransport, AsyncClient

from app import auth, journey
from app.db import SessionLocal, init_db
from app.main import app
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


async def login(http, user, pw):
    r = await http.post("/api/auth/login", json={"username": user, "password": pw})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def main():
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        a = WaNumber(label="Clínica A", phone_number_id="evo:a", channel="evolution", evo_instance="a",
                     webhook_token="ta", site_key="KEYA", display_phone_number="+55 31 99999-0000")
        b = WaNumber(label="Clínica B", phone_number_id="evo:b", channel="evolution", evo_instance="b", webhook_token="tb")
        s.add_all([a, b])
        await s.commit()
        A, B = a.id, b.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        adm = await login(http, "admin", "admin-senha-forte")
        await http.post("/api/auth/users", headers=adm,
                        json={"username": "nicolas", "password": "nicolas-senha-1", "number_ids": [A]})
        nic = await login(http, "nicolas", "nicolas-senha-1")

        print("IA sem chave")
        fw = (await http.get("/api/forms/frameworks", headers=nic)).json()
        check("11 métodos de qualificação", len(fw["frameworks"]) == 11, len(fw["frameworks"]))
        d = (await http.post("/api/forms/ai-generate", headers=nic, json={"framework": "spin", "number_id": A})).json()
        check("sem Gemini: entrega o modelo do método", d["source"] == "modelo" and len(d["fields"]) >= 4, d.get("source"))

        print("painel")
        r = await http.post("/api/forms", headers=nic, json={"title": "Captação Implante", "wa_number_id": B})
        check("nicolas não cria formulário na linha B", r.status_code == 404, r.status_code)
        body = {
            "title": "Captação Implante", "wa_number_id": A, "headline": "Avaliação gratuita",
            "capi_token": "SEGREDO", "pixel_id": "123",
            "fields": [
                {"id": "nome", "label": "Seu nome", "type": "text"},
                {"id": "zap", "label": "WhatsApp", "type": "phone"},
                {"id": "quando", "label": "Quando?", "type": "choice", "options": ["Já", "Depois"]},
                {"id": "mail", "label": "E-mail", "type": "email", "required": False},
            ],
            "settings": {"whatsapp_redirect": True, "consent_enabled": True},
        }
        f = (await http.post("/api/forms", headers=nic, json=body)).json()
        check("formulário criado com slug", f["slug"].startswith("captacao-implante-"), f["slug"])
        check("token da CAPI não volta", f["capi_token"] == "" and f["capi_token__set"])
        slug = f["slug"]
        check("admin vê o formulário do nicolas", len((await http.get("/api/forms", headers=adm)).json()) == 1)
        await http.post("/api/auth/users", headers=adm, json={"username": "outra", "password": "outra-senha-12", "number_ids": [B]})
        outra = await login(http, "outra", "outra-senha-12")
        check("outra usuária não vê", (await http.get("/api/forms", headers=outra)).json() == [])
        check("outra usuária não abre por id", (await http.get(f"/api/forms/{f['id']}/responses", headers=outra)).status_code == 404)

        print("teste de aviso")
        enviados = []

        async def fake_send(cfg, to, text):
            enviados.append((to, text))
            return {}

        from app.services import evolution
        real_send, evolution.send_text = evolution.send_text, fake_send
        tn = {"wa_number_id": A, "phone": "31 97777-6666", "title": "Captação Implante", "fields": body["fields"]}
        r = await http.post("/api/forms/test-notify", headers=nic, json=tn)
        check("teste de aviso enviado", r.status_code == 200 and len(enviados) == 1, r.text)
        check("vai pro número digitado", enviados and enviados[0][0] == "5531977776666", enviados)
        print("lista do kanban pelo WhatsApp da linha")
        antes = list(enviados)
        enviados.clear()
        r = await http.post(f"/api/crm/numbers/{A}/send-list", headers=nic, json={"to": "(31) 97777-5555", "text": "*Orçamentos*\n1. Ana"})
        check("lista enviada pro número digitado", r.status_code == 200 and enviados == [("5531977775555", "*Orçamentos*\n1. Ana")], (r.text, enviados))
        r = await http.post(f"/api/crm/numbers/{B}/send-list", headers=nic, json={"to": "31977775555", "text": "x"})
        check("lista: não envia por linha de outro usuário", r.status_code in (403, 404) and len(enviados) == 1, r.status_code)
        tgt = (await http.get(f"/api/crm/numbers/{A}/send-list", headers=nic)).json()
        check("lista: linha Evolution pode enviar", tgt["can_send"] is True, tgt)
        enviados[:] = antes
        check("mensagem de teste com exemplo", enviados and "Teste de aviso" in enviados[0][1] and "Quando?: Já" in enviados[0][1], enviados)
        r = await http.post("/api/forms/test-notify", headers=nic, json={**tn, "phone": "123"})
        check("número curto: recusa", r.status_code == 400, r.text)
        r = await http.post("/api/forms/test-notify", headers=nic, json={**tn, "wa_number_id": B})
        check("linha de outro cliente: recusa", r.status_code == 404, r.status_code)

        print("aviso para o número da própria linha")
        enviados.clear()
        r = await http.post("/api/forms/test-notify", headers=nic, json={**tn, "phone": "", "line_number": True})
        check("só a linha: vai pro número da linha", r.status_code == 200 and [e[0] for e in enviados] == ["5531999990000"],
              (r.text, enviados))
        enviados.clear()
        r = await http.post("/api/forms/test-notify", headers=nic, json={**tn, "line_number": True})
        check("digitado + linha: dois avisos", r.status_code == 200 and sorted(e[0] for e in enviados)
              == ["5531977776666", "5531999990000"], enviados)
        enviados.clear()
        r = await http.post("/api/forms/test-notify", headers=nic,
                            json={**tn, "phone": "(31) 99999-0000", "line_number": True})
        check("mesmo número nos dois: um aviso só", r.status_code == 200 and len(enviados) == 1, enviados)
        from app import forms as forms_mod
        async with SessionLocal() as s:
            line_b = await s.get(WaNumber, B)
        check("linha sem número conhecido fica de fora", forms_mod.notify_targets("", True, line_b) == [])
        await http.post("/api/auth/users", headers=adm, json={"username": "bia", "password": "bia-senha-1234", "number_ids": [B]})
        bia = await login(http, "bia", "bia-senha-1234")
        r = await http.post("/api/forms/test-notify", headers=bia, json={**tn, "wa_number_id": B, "phone": "", "line_number": True})
        check("linha sem número: explica na tela", r.status_code == 400 and "número" in r.json()["detail"], r.text)
        r = await http.post("/api/forms/test-notify", headers=nic, json={**tn, "phone": ""})
        check("sem número e sem a opção: recusa", r.status_code == 400, r.text)

        async def broken_send(cfg, to, text):
            raise RuntimeError("instância desconectada")

        evolution.send_text = broken_send
        r = await http.post("/api/forms/test-notify", headers=nic, json=tn)
        check("falha da instância aparece na tela", r.status_code == 502 and "desconectada" in r.json()["detail"], r.text)
        evolution.send_text = real_send

        print("página pública")
        p = (await http.get(f"/api/forms/public/{slug}")).json()
        check("público sem login", p["headline"] == "Avaliação gratuita")
        check("público não expõe token nem webhook", "capi_token" not in p and "webhook_url" not in p["settings"])
        check("público leva a tag da jornada da linha", p["site_key"] == "KEYA")
        check("destino do WhatsApp = número da linha", p["whatsapp"]["phone"] == "5531999990000", p["whatsapp"])

        TL = "1790195601229_17901956838213"
        async with SessionLocal() as s:
            number = await s.get(WaNumber, A)
            s.add(journey.build_event(number, {"tl": TL, "event_name": "page_view", "page_url": f"https://x/f/{slug}?utm_source=google&utm_medium=cpc&utm_campaign=implante",
                                               "utm": {"source": "google", "medium": "cpc", "campaign": "implante"}}, None, None))
            await s.commit()

        print("preenchimento abandonado")
        part = lambda sid, answers, step, **kw: http.post(
            f"/api/forms/public/{slug}/partial", json={"sid": sid, "answers": answers, "step": step, **kw})
        r = await part("visita-vazia-1", {}, 0)
        check("rascunho vazio não grava", r.json()["saved"] is False, r.text)
        r = await part("x", {"nome": "Zé"}, 1)
        check("sid inválido não grava", r.json()["saved"] is False, r.text)
        r = await http.post(f"/api/forms/public/{slug}/partial", content='{"sid":"visita-jose-1","answers":{"nome":"José"},"step":1}',
                            headers={"Content-Type": "text/plain"})
        check("aceita sendBeacon (text/plain)", r.json()["saved"] is True, r.text)
        await part("visita-jose-1", {"nome": "José", "zap": "3199", "intruso": "x"}, 2)
        await part("visita-maria-1", {"nome": "Maria"}, 1, tl=TL)
        pl = (await http.get(f"/api/forms/{f['id']}/partials", headers=nic)).json()
        jose = next((p for p in pl if p["answers"].get("nome") == "José"), None)
        check("dois abandonos listados", len(pl) == 2, pl)
        check("rascunho atualizado, sem campo desconhecido", jose and jose["answers"] == {"nome": "José", "zap": "3199"} and jose["step"] == 2, jose)
        check("outra usuária não vê abandonos", (await http.get(f"/api/forms/{f['id']}/partials", headers=outra)).status_code == 404)
        lst = (await http.get("/api/forms", headers=nic)).json()
        check("contador de abandonos", lst[0]["partials"] == 2, lst[0].get("partials"))

        sub = lambda answers, **kw: http.post(f"/api/forms/public/{slug}/submit", json={"answers": answers, **kw})
        r = await sub({"nome": "Maria", "zap": "(31) 98888-7777", "quando": "Já"})
        check("sem consentimento: recusa", r.status_code == 400 and "consentimento" in r.json()["detail"], r.text)
        r = await sub({"nome": "Maria", "zap": "123", "quando": "Já"}, consent=True)
        check("telefone inválido: recusa", r.status_code == 400, r.text)
        r = await sub({"nome": "Maria", "zap": "(31) 98888-7777", "quando": "Talvez"}, consent=True)
        check("opção fora da lista: recusa", r.status_code == 400, r.text)
        r = await sub({"nome": "Robô"}, website="spam")
        check("honeypot finge sucesso", r.status_code == 200)
        r = await sub({"nome": "Maria", "zap": "(31) 98888-7777", "quando": "Já", "mail": "maria@x.com"}, consent=True, tl=TL,
                      sid="visita-maria-1")
        out = r.json()
        check("envio aceito", r.status_code == 200 and out["ok"], r.text)
        check("redireciona pro WhatsApp com o tl", out["redirect_url"].startswith("https://wa.me/5531999990000") and "tl%3D" in out["redirect_url"], out["redirect_url"])
        from urllib.parse import parse_qs, urlparse
        txt = parse_qs(urlparse(out["redirect_url"]).query)["text"][0]
        check("sem a opção: mensagem pronta sem as respostas", "Quando?" not in txt, txt)
        await asyncio.sleep(0.2)

        async with SessionLocal() as s:
            c = (await s.execute(__import__("sqlalchemy").select(Contact))).scalars().first()
            check("lead criado no CRM da linha A", c is not None and c.wa_number_id == A and c.origin == "form", c and (c.wa_number_id, c.origin))
            check("nome e telefone do lead", c.name == "Maria" and c.wa_id == "5531988887777", (c.name, c.wa_id))
            check("respostas na nota", "Quando?: Já" in (c.note or ""))
            check("jornada ligada pelo TL_ID", c.transaction_id == TL and c.match_method == "transaction_id")
            check("origem recuperada (google)", (c.last_utm or {}).get("campaign") == "implante", c.last_utm)
            cid = c.id

        rs = (await http.get(f"/api/forms/{f['id']}/responses", headers=nic)).json()
        check("resposta listada com contato e tl", len(rs) == 1 and rs[0]["contact_id"] == cid and rs[0]["transaction_id"] == TL)
        cr = (await http.get(f"/api/forms/contact/{cid}", headers=nic)).json()
        check("respostas no painel do contato", cr[0]["form_title"] == "Captação Implante" and len(cr[0]["answers"]) == 4, cr)
        lst = (await http.get("/api/forms", headers=nic)).json()
        check("contador de visitas e leads", lst[0]["views"] == 1 and lst[0]["responses"] == 1, (lst[0]["views"], lst[0]["responses"]))
        pl = (await http.get(f"/api/forms/{f['id']}/partials", headers=nic)).json()
        check("quem enviou sai dos abandonos", len(pl) == 1 and pl[0]["answers"]["nome"] == "José", pl)
        r = await part("visita-maria-1", {"nome": "Maria"}, 1)
        check("salvamento atrasado não reabre", r.json()["saved"] is False, r.text)
        r = await http.delete(f"/api/forms/{f['id']}/partials/{pl[0]['id']}", headers=nic)
        check("apaga abandono", r.status_code == 204 and (await http.get(f"/api/forms/{f['id']}/partials", headers=nic)).json() == [])
        ev = (await http.get(f"/api/journeys/{TL}", headers=nic)).json()
        check("form_submit na linha do tempo da jornada", any(e["event_name"] == "form_submit" for e in ev["events"]))

        print("clonar")
        await http.patch(f"/api/forms/{f['id']}", headers=nic, json={
            "whatsapp_notify": "31977776666",
            "settings": {**f["settings"], "whatsapp_phone": "31988887777", "webhook_url": "https://hook.ex/x"},
        })
        r = await http.post(f"/api/forms/{f['id']}/clone", headers=nic, json={"wa_number_id": B})
        check("nicolas não clona pra linha B", r.status_code == 404, r.status_code)
        r = await http.post(f"/api/forms/{f['id']}/clone", headers=outra, json={"wa_number_id": B})
        check("outra usuária não clona o que não vê", r.status_code == 404, r.status_code)
        r = await http.post(f"/api/forms/{f['id']}/clone", headers=adm, json={"wa_number_id": B})
        c = r.json()
        cf = c.get("form", {})
        check("clone na linha B", r.status_code == 200 and cf["wa_number_id"] == B, r.text)
        check("clone com link novo e pausado", cf["slug"] != slug and cf["active"] is False, cf.get("slug"))
        check("clone leva perguntas e textos", cf["fields"] == f["fields"] and cf["headline"] == "Avaliação gratuita")
        check("clone sem respostas", cf["responses"] == 0 and cf["views"] == 0)
        check("clone não leva Pixel/token próprios", cf["pixel_id"] == "" and not cf["capi_token__set"] and cf["settings"]["use_line_pixel"])
        check("clone não leva número, aviso nem webhook",
              cf["settings"]["whatsapp_phone"] == "" and cf["whatsapp_notify"] == "" and cf["settings"]["webhook_url"] == "", cf["settings"])
        check("clone avisa o que zerou", len(c["reset"]) >= 3, c["reset"])
        check("clone mantém o redirecionamento ligado", cf["settings"]["whatsapp_redirect"] is True)
        check("outra usuária vê o clone na linha dela", len((await http.get("/api/forms", headers=outra)).json()) == 1)
        r = await http.post(f"/api/forms/{f['id']}/clone", headers=nic, json={"wa_number_id": A})
        cs = r.json()
        check("cópia na mesma linha leva tudo", cs["form"]["title"].endswith("(cópia)") and cs["form"]["capi_token__set"]
              and cs["form"]["whatsapp_notify"] == "31977776666" and cs["reset"] == [], cs)

        print("respostas na mensagem pronta do WhatsApp")
        r = await http.patch(f"/api/forms/{f['id']}", headers=nic, json={"settings": {**f["settings"], "whatsapp_include_answers": True}})
        check("liga 'respostas na mensagem'", r.status_code == 200 and r.json()["settings"]["whatsapp_include_answers"] is True, r.text)
        r = await sub({"nome": "Maria", "zap": "(31) 98888-7777", "quando": "Já", "mail": "maria@x.com"}, consent=True, tl=TL,
                      sid="visita-maria-1")
        txt = parse_qs(urlparse(r.json()["redirect_url"]).query)["text"][0]
        check("com a opção: respostas vão na mensagem, tl no fim",
              txt.startswith(f["settings"]["whatsapp_message"]) and "*Seu nome:* Maria" in txt and "*Quando?:* Já" in txt
              and txt.rstrip().endswith(f"tl={TL}"), txt)
        await http.patch(f"/api/forms/{f['id']}", headers=nic, json={"settings": {**f["settings"], "whatsapp_include_answers": False}})

        print("origem das respostas")
        r = await sub({"nome": "Ana", "zap": "(31) 97777-1111", "quando": "Já"}, consent=True,
                      url=f"https://t/f/{slug}?tm_source=ig&utm_medium=paid_social&utm_campaign=%5BLEAD%5D+NOV&utm_content=AD+3&utm_term=ADSET+2&fbclid=Iw")
        r = await sub({"nome": "Bia", "zap": "(31) 97777-2222", "quando": "Já"}, consent=True,
                      url=f"https://t/f/{slug}?utm_source=fb&utm_medium=paid&utm_content=120248875897040210&utm_term=120248399630390210&utm_campaign=120248398889950210")
        async with SessionLocal() as s:
            from app.models import AdCampaign
            s.add(AdCampaign(ad_id="120248875897040210", ad_name="Vídeo implante", adset_name="Público 30-55",
                             campaign_name="[CONV] Implante", status="resolved", resolved_number_id=A))
            s.add(AdCampaign(ad_id="999999999999", ad_name="Anúncio de outro cliente", campaign_name="Segredo",
                             status="resolved", resolved_number_id=B))
            await s.commit()
        lst = (await http.get(f"/api/forms/{f['id']}/responses", headers=nic)).json()
        ana = next(x for x in lst if x["answers"].get("nome") == "Ana")["source"]
        bia = next(x for x in lst if x["answers"].get("nome") == "Bia")["source"]
        check("UTM com nomes: plataforma, campanha, conjunto e anúncio",
              ana["platform"] == "Instagram" and ana["paid"] and ana["campaign"] == "[LEAD] NOV"
              and ana["adset"] == "ADSET 2" and ana["ad"] == "AD 3", ana)
        check("UTM com ids: nome do anúncio pelo cache de campanhas",
              bia["platform"] == "Facebook" and bia["ad"] == "Vídeo implante" and bia["adset"] == "Público 30-55"
              and bia["campaign"] == "[CONV] Implante" and bia["ad_id"] == "120248875897040210" and not bia["pending"], bia)
        await sub({"nome": "Caio", "zap": "(31) 97777-3333", "quando": "Já"}, consent=True,
                  url=f"https://t/f/{slug}?utm_source=fb&utm_content=999999999999&utm_content=%3DHYPERLINK(1)")
        lst = (await http.get(f"/api/forms/{f['id']}/responses", headers=nic)).json()
        caio = next(x for x in lst if x["answers"].get("nome") == "Caio")["source"]
        check("id de anúncio de outro cliente na URL: não mostra o nome dele",
              caio["ad"] == "999999999999" and "Segredo" not in str(caio) and caio["pending"], caio)
        from app import form_source, settings_store
        from app.services import meta_ads
        pedidos = []
        real_schedule, form_source._schedule = form_source._schedule, lambda cfg, nid, ids: pedidos.append((meta_ads.ads_token(cfg), ids))
        async with SessionLocal() as s:
            await settings_store.save(s, {"meta_ads_token": "TOKEN-GLOBAL-DA-AGENCIA"})
        await http.get(f"/api/forms/{f['id']}/responses", headers=nic)
        check("busca o nome só com o token da própria linha, nunca o global",
              pedidos and all(tok != "TOKEN-GLOBAL-DA-AGENCIA" for tok, _ in pedidos), pedidos)
        form_source._schedule = real_schedule

        print("quiz")
        qbody = {
            "title": "Quiz Sorriso", "wa_number_id": A,
            "fields": [
                {"id": "dor", "label": "Sente dor?", "type": "choice", "options": ["Sim", "Não"],
                 "points": {"Sim": 10, "Não": 0, "Fantasma": 99}, "images": {"Sim": "https://img/s.png", "Não": "javascript:x"}},
                {"id": "o_que", "label": "O que incomoda?", "type": "multi", "options": ["Cor", "Forma, tamanho", "Falha"],
                 "points": {"Cor": 2, "Forma, tamanho": 3, "Falha": "5,5"}},
                {"id": "nome", "label": "Nome", "type": "text"},
                {"id": "zap", "label": "WhatsApp", "type": "phone"},
            ],
            "settings": {"kind": "quiz", "whatsapp_redirect": True, "whatsapp_phone": "5531999990000",
                         "whatsapp_message": "Oi! Fiz o quiz.", "quiz_show_score": True,
                         "quiz_results": [
                             {"title": "Urgente", "text": "Agende já", "min": 10},
                             {"title": "Estética", "min": "", "max": 9.99, "image": "ftp://x"},
                             {"title": ""},
                         ]},
        }
        qf = (await http.post("/api/forms", headers=nic, json=qbody)).json()
        qfield = qf["fields"][0]
        check("quiz: pontos só das opções que existem", qfield["points"] == {"Sim": 10}, qfield.get("points"))
        check("quiz: imagem só http(s)", qfield["images"] == {"Sim": "https://img/s.png"}, qfield.get("images"))
        check("quiz: pontos decimais com vírgula", qf["fields"][1]["points"]["Falha"] == 5.5, qf["fields"][1])
        res = qf["settings"]["quiz_results"]
        check("quiz: resultados limpos (sem título some, imagem inválida vazia)",
              [r["title"] for r in res] == ["Urgente", "Estética"] and res[1]["image"] == "" and res[1]["min"] is None, res)
        pub = (await http.get(f"/api/forms/public/{qf['slug']}")).json()
        check("quiz: página pública sem os pontos nem as faixas",
              "points" not in str(pub["fields"]) and "quiz_results" not in pub["settings"] and pub["settings"]["kind"] == "quiz", pub)
        qsub = lambda answers: http.post(f"/api/forms/public/{qf['slug']}/submit", json={"answers": answers})
        r = (await qsub({"dor": "Sim", "o_que": ["Cor", "Forma, tamanho"], "nome": "Lia", "zap": "(31) 97777-1111"})).json()
        check("quiz: soma os pontos (multi com vírgula na opção) e escolhe a faixa",
              r["quiz"] == {"title": "Urgente", "text": "Agende já", "image": "", "score": 15}, r.get("quiz"))
        check("quiz: resultado na mensagem do WhatsApp", "Meu%20resultado%3A%2A%20Urgente" in r["redirect_url"], r["redirect_url"])
        r = (await qsub({"dor": "Não", "o_que": ["Falha"], "nome": "Rui", "zap": "(31) 97777-2222"})).json()
        check("quiz: outra faixa", r["quiz"]["title"] == "Estética" and r["quiz"]["score"] == 5.5, r.get("quiz"))
        qlst = (await http.get(f"/api/forms/{qf['id']}/responses", headers=nic)).json()
        lia = next(x for x in qlst if x["answers"].get("nome") == "Lia")
        check("quiz: resultado gravado na resposta", lia["quiz_result"] == "Urgente" and lia["quiz_score"] == 15, lia)
        async with SessionLocal() as s:
            from app.models import Contact as _C
            c = await s.get(_C, lia["contact_id"])
            check("quiz: resultado na anotação do lead no CRM", "🏆 Resultado: Urgente (15 pts)" in (c.note or ""), c.note)
        await http.patch(f"/api/forms/{qf['id']}", headers=nic, json={"settings": {
            **qf["settings"], "whatsapp_message": "Deu {resultado} com {pontos} pontos", "quiz_show_result": False}})
        r = (await qsub({"dor": "Sim", "o_que": ["Cor"], "nome": "Teo", "zap": "(31) 97777-3333"})).json()
        check("quiz: {resultado} e {pontos} na mensagem", "Deu%20Urgente%20com%2012%20pontos" in r["redirect_url"]
              and "Meu%20resultado" not in r["redirect_url"], r["redirect_url"])
        check("quiz: resultado escondido na tela final", r["quiz"] is None, r.get("quiz"))
        plain = (await http.get(f"/api/forms/public/{slug}")).json()
        r = (await http.get("/api/forms", headers=nic)).json()
        check("formulário comum continua 'form'", next(x for x in r if x["slug"] == slug)["settings"]["kind"] == "form")

        await http.patch(f"/api/forms/{f['id']}", headers=nic, json={"active": False})
        check("pausado: link público some", (await http.get(f"/api/forms/public/{slug}")).status_code == 404)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
