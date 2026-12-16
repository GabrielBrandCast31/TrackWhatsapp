"""Eventos personalizados por linha, valor do orcamento e relatorio comercial semanal. Sem rede:

    cd backend && ./.venv/bin/python tests/test_custom_events_report.py
"""
import asyncio, io, os, pathlib, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'rep.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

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

        print("relatório comercial")
        r = await http.get(f"/api/crm/reports/commercial.xlsx?number_id={A}", headers=H)
        check("baixa o .xlsx", r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
              and "relatorio-comercial-Cl" in r.headers["content-disposition"], (r.status_code, r.text[:200]))
        wb = load_workbook(io.BytesIO(r.content))
        check("quatro abas", wb.sheetnames == ["Resumo", "Campanhas", "Leads", "Por dia"], wb.sheetnames)
        leads = list(wb["Leads"].iter_rows(min_row=2, values_only=True))
        names = sorted(row[2] for row in leads)
        check("só leads de anúncio da semana (CTWA + formulário pago)", names == ["Ana", "Bia"], names)
        head = [c.value for c in wb["Leads"][1]]
        ana = dict(zip(head, next(r_ for r_ in leads if r_[2] == "Ana")))
        bia = dict(zip(head, next(r_ for r_ in leads if r_[2] == "Bia")))
        check("etapa com o nome do funil da linha", ana["Etapa atual"] == "Serviço fechado", ana["Etapa atual"])
        check("valores do lead", ana["Valor fechamento"] == 3000 and ana["Valor orçamento"] == 3500
              and ana["Valor conversões"] == 3000, ana)
        check("conversão de teste fica de fora", ana["Conversões enviadas"].startswith("Purchase")
              and "Lead" not in ana["Conversões enviadas"], ana["Conversões enviadas"])
        check("tempo da 1ª resposta", ana["1ª resposta (min)"] == 12.0, ana["1ª resposta (min)"])
        check("formulário com as respostas", "Quando?: Esta semana" in bia["Formulário"]
              and "[qualificado]" in bia["Formulário"], bia["Formulário"])
        check("utm do formulário pago", bia["utm_campaign"] == "[LEAD] Recife" and "Instagram" in bia["Origem"], bia)
        resumo = {row[0]: row[1] for row in wb["Resumo"].iter_rows(min_row=5, values_only=True) if row[0]}
        check("resumo: 2 leads, 1 fechado", resumo.get("Leads de anúncio") == 2
              and resumo.get("Chegaram em “Serviço fechado”") == 1, resumo)
        check("resumo: orçamentos somados", resumo.get("Valor em orçamentos/propostas") == 5300.5, resumo)
        check("resumo: valor fechado", resumo.get("Valor fechado") == 3000, resumo)
        dias = list(wb["Por dia"].iter_rows(min_row=2, values_only=True))
        check("por dia: 7 dias", len(dias) == 7, len(dias))
        async with SessionLocal() as s:
            evil = await s.get(Contact, ids["form"])
            evil.note = '=HYPERLINK("http://x.example","clique")'
            evil.utm = {**evil.utm, "utm_content": "+cmd|' /C calc'!A0"}
            await s.commit()
        r = await http.get(f"/api/crm/reports/commercial.xlsx?number_id={A}", headers=H)
        wbx = load_workbook(io.BytesIO(r.content))
        head = [c.value for c in wbx["Leads"][1]]
        cells = {}
        for row in wbx["Leads"].iter_rows(min_row=2):
            if row[2].value == "Bia":
                cells = dict(zip(head, row))
        check("texto com = não vira fórmula", cells["Nota"].data_type == "s"
              and cells["Nota"].value.startswith("=HYPERLINK"), (cells["Nota"].data_type, cells["Nota"].value))
        check("utm com + continua texto", cells["utm_content"].data_type == "s")
        r = await http.get(f"/api/crm/reports/commercial.xlsx?number_id={A}&start=2020-01-06", headers=H)
        wb2 = load_workbook(io.BytesIO(r.content))
        check("semana escolhida sem leads: planilha vazia mas válida",
              r.status_code == 200 and wb2["Leads"].max_row == 1, wb2["Leads"].max_row)
        r = await http.get("/api/crm/reports/commercial.xlsx", headers=H)
        wb3 = load_workbook(io.BytesIO(r.content))
        check("sem linha: todas as linhas do usuário", wb3["Leads"].max_row - 1 == 3, wb3["Leads"].max_row)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
