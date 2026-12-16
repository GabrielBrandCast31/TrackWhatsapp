"""Eventos personalizados por linha, valor do orcamento e relatorio comercial semanal. Sem rede:

    cd backend && ./.venv/bin/python tests/test_custom_events_report.py
"""
import asyncio, os, pathlib, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'rep.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

from httpx import ASGITransport, AsyncClient

from app import auth
from app.db import SessionLocal, init_db
from app.main import app
from app.models import Contact, Conversion, FormResponse, LeadForm, WaNumber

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
    now = datetime.now(timezone.utc)
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        a = WaNumber(label="Clínica Dr. João", phone_number_id="evo:a", channel="evolution", evo_instance="a",
                     webhook_token="a", overrides={"crm_funnel": {"preset": "servicos"}})
        b = WaNumber(label="Outra", phone_number_id="evo:b", channel="evolution", evo_instance="b", webhook_token="b")
        s.add_all([a, b])
        await s.flush()
        A, B = a.id, b.id
        ad = Contact(wa_id="5531900000001", phone_e164="+5531900000001", name="Ana", wa_number_id=A, utm={},
                     ctwa_clid="CLID1", source_id="AD1", source_type="ad", ad_headline="Implante em 1 dia",
                     created_at=now - timedelta(days=1), mql_at=now, scheduled_at=now, closed_at=now,
                     deal_value=3000.0, quote_value=3500.0, stage="fechado",
                     first_response_at=now - timedelta(days=1) + timedelta(minutes=12))
        form_lead = Contact(wa_id="5531900000002", phone_e164="+5531900000002", name="Bia", wa_number_id=A,
                            utm={"utm_source": "ig", "utm_medium": "paid_social", "utm_campaign": "[LEAD] Recife"},
                            created_at=now - timedelta(days=2), origin="form", stage="agendado",
                            scheduled_at=now, quote_value=1200.0)
        organic = Contact(wa_id="5531900000003", name="Caio", wa_number_id=A, utm={}, created_at=now, origin="webhook")
        old = Contact(wa_id="5531900000004", wa_number_id=A, utm={}, ctwa_clid="OLD", created_at=now - timedelta(days=30))
        other = Contact(wa_id="5531900000005", wa_number_id=B, utm={}, ctwa_clid="CLIDB", created_at=now)
        s.add_all([ad, form_lead, organic, old, other])
        await s.flush()
        form = LeadForm(wa_number_id=A, slug="f-1", title="Avaliação", fields=[{"id": "q1", "label": "Quando?", "type": "text"}])
        s.add(form)
        await s.flush()
        s.add_all([
            Conversion(contact_id=ad.id, event_name="Purchase", event_id="r-1", value=3000.0),
            Conversion(contact_id=ad.id, event_name="Lead", event_id="r-2", value=None, is_test=True),
            FormResponse(form_id=form.id, contact_id=form_lead.id, answers={"q1": "Esta semana"}, qualified=True),
        ])
        await s.commit()
        ids = {"ad": ad.id, "form": form_lead.id}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("eventos personalizados da linha")
        r = await http.get(f"/api/crm/numbers/{A}/custom-events", headers=H)
        check("começa vazio", r.status_code == 200 and r.json()["events"] == [], r.text)
        body = {"events": [{"name": "OrcamentoEnviado", "label": "Orçamento enviado", "value": 150},
                           {"name": "AgendamentoConfirmado", "label": ""}]}
        r = await http.put(f"/api/crm/numbers/{A}/custom-events", headers=H, json=body)
        check("salva os eventos", r.status_code == 200 and [e["name"] for e in r.json()["events"]]
              == ["OrcamentoEnviado", "AgendamentoConfirmado"], r.text)
        check("valor padrão guardado", r.json()["events"][0]["value"] == 150.0)
        r = await http.get(f"/api/crm/numbers/{B}/custom-events", headers=H)
        check("cada linha tem os seus", r.json()["events"] == [])
        for bad, why in (({"name": "Orçamento"}, "acento"), ({"name": "1Evento"}, "começa com número"),
                         ({"name": "__none__"}, "reservado")):
            r = await http.put(f"/api/crm/numbers/{A}/custom-events", headers=H, json={"events": [bad]})
            check(f"recusa nome inválido ({why})", r.status_code == 400, r.text)
        r = await http.put(f"/api/crm/numbers/{A}/custom-events", headers=H,
                           json={"events": [{"name": "X1"}, {"name": "X1"}]})
        check("recusa repetido", r.status_code == 400)
        r = await http.get(f"/api/crm/numbers/{A}/funnel", headers=H)
        check("salvar eventos não mexe no funil", r.json()["preset"] == "servicos")
        r = await http.get(f"/api/crm/numbers/{A}/custom-events")
        check("sem login: 401", r.status_code == 401)

        print("valor do orçamento")
        r = await http.patch(f"/api/crm/contacts/{ids['form']}", headers=H, json={"quote_value": 1800.5})
        check("salva o valor do orçamento", r.status_code == 200 and r.json()["quote_value"] == 1800.5, r.text)
        r = await http.patch(f"/api/crm/contacts/{ids['form']}", headers=H, json={"quote_value": -1})
        check("recusa negativo", r.status_code == 400)
        rows = {c["id"]: c for c in (await http.get(f"/api/crm/contacts?number_id={A}", headers=H)).json()}
        check("lista traz o valor do orçamento", rows[ids["form"]]["quote_value"] == 1800.5)

        print("relatório comercial (HTML)")
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}", headers=H)
        page = r.text
        check("abre o HTML", r.status_code == 200 and r.headers["content-type"].startswith("text/html")
              and page.startswith("<!DOCTYPE html>"), (r.status_code, page[:120]))
        check("cliente e modelo do funil da linha", "Clínica Dr. João" in page and "Serviços / orçamento" in page)
        check("só leads de anúncio (Ana e Bia, sem Caio)", "<td>Ana</td>" in page and "<td>Bia</td>" in page
              and "Caio" not in page)
        check("números do modelo de serviços", "Orçamento enviado" in page and "Serviço fechado" in page
              and "Valor em orçamento enviado" in page, "")
        check("valor fechado e orçamentos", "R$ 3.000,00" in page and "R$ 5.300,50" in page)
        check("tempo médio de resposta", "12 min" in page)
        check("botão de salvar em PDF", "window.print()" in page)
        check("sem script de terceiros (só o próprio, embutido)", "<script src" not in page and "http" not in page.split("<script>")[1])
        check("o que mais converte: campanhas, conjuntos e anúncios",
              all(x in page for x in ('id="p-campaign"', 'id="p-adset"', 'id="p-ad"', "O que mais converte")))
        check("detalhe ao passar o mouse", "data-tip=" in page)
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}&funnel=clinica", headers=H)
        check("outro modelo: clínica", "Clínica / saúde" in r.text and "Compareceu" in r.text
              and "Serviço fechado" not in r.text, "")
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}&funnel=inventado", headers=H)
        check("modelo desconhecido: 400", r.status_code == 400)

        async with SessionLocal() as s:
            evil = await s.get(Contact, ids["form"])
            evil.name = '<script>alert(1)</script>'
            evil.utm = {**evil.utm, "utm_campaign": '<img src=x onerror=alert(2)>'}
            await s.commit()
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}", headers=H)
        check("texto do lead escapado (sem HTML injetado)", "<script>alert" not in r.text
              and "<img src=x" not in r.text and "&lt;script&gt;" in r.text, "")
        async with SessionLocal() as s:
            line = await s.get(WaNumber, A)
            line.overrides = {**line.overrides, "crm_funnel": {"preset": "personalizado", "labels": {
                "fechado": '<img src=x onerror=alert(3)>', "agendado": '"><svg onload=alert(4)>'}, "hidden": []}}
            await s.commit()
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}", headers=H)
        raw = r.text
        check("nome de etapa malicioso não vira HTML (destaques, tooltips, tabelas)",
              "<img src=x" not in raw and "<svg onload" not in raw and "&lt;img src=x" in raw, "")
        import html as _html, re as _re
        tips = [_html.unescape(t) for t in _re.findall(r'data-tip="([^"]*)"', raw)]
        check("tooltip (vai pro innerHTML) também escapado", tips and all("<img src=x" not in t and "<svg" not in t
              for t in tips), [t for t in tips if "<img" in t][:1])
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}&start=2020-01-06", headers=H)
        check("semana sem leads: página válida", r.status_code == 200 and "Nenhum lead de anúncio" in r.text)
        r = await http.get("/api/crm/reports/commercial.html", headers=H)
        check("sem linha: todas as linhas", r.status_code == 200 and "Outra" in r.text)
        r = await http.get(f"/api/crm/reports/commercial.html?number_id={A}")
        check("sem login: 401", r.status_code == 401)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
