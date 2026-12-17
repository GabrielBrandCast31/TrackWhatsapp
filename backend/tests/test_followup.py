"""Follow-up programado: frase de "me chama depois" leva o lead pra coluna Follow-up e
programa as mensagens; cliente respondendo ou lead saindo da coluna cancela. Sem rede:

    cd backend && ./.venv/bin/python tests/test_followup.py
"""
import asyncio, os, pathlib, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'fu.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"
os.environ["FOLLOWUP_POLL_SECONDS"] = "0"
os.environ["SUPER_REPORT_POLL_SECONDS"] = "0"
os.environ["CRM_AUTO_SYNC_SECONDS"] = "0"

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import auth, followup
from app.attendance import TZ
from app.db import SessionLocal, init_db
from app.evolution_ingest import build_simulated_payload, ingest_event
from app.main import app
from app.models import Contact, Conversion, FollowupTask, WaNumber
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


sent = []


async def fake_send(cfg, to, text):
    sent.append((to, text))
    return {"key": {"id": f"FU{len(sent)}"}}


evolution.send_text = fake_send
seq = 0


async def msg(number_id, wa_id, text, from_me=False):
    global seq
    seq += 1
    async with SessionLocal() as s:
        number = await s.get(WaNumber, number_id)
        p = build_simulated_payload(instance="loja", wa_id=wa_id, name="Maria Souza", text=text, ctwa_clid=None,
                                    ad_id=None, source_url=None, from_me=from_me)
        p["data"]["key"]["id"] = f"M{seq}"
        return await ingest_event(s, p, number)


async def contact(wa_id):
    async with SessionLocal() as s:
        return (await s.execute(select(Contact).where(Contact.wa_id == wa_id))).scalars().one()


async def tasks(cid):
    async with SessionLocal() as s:
        return (await s.execute(select(FollowupTask).where(FollowupTask.contact_id == cid)
                                .order_by(FollowupTask.id))).scalars().all()


async def main():
    print("janela de envio")
    cfg = {**followup.DEFAULTS, "window_start": "08:00", "window_end": "20:00", "weekdays_only": True}
    sat_night = datetime(2026, 12, 19, 22, 0, tzinfo=TZ)  # sábado 22h
    fit = followup.fit_window(sat_night, cfg).astimezone(TZ)
    check("fora do horário e fim de semana → segunda 08:00", (fit.weekday(), fit.hour, fit.minute) == (0, 8, 0), fit)
    early = followup.fit_window(datetime(2026, 12, 16, 6, 30, tzinfo=TZ), cfg).astimezone(TZ)
    check("cedo demais → 08:00 do mesmo dia", (early.day, early.hour) == (16, 8), early)

    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        line = WaNumber(label="Loja", phone_number_id="evo:loja", channel="evolution", evo_instance="loja",
                        webhook_token="t", evo_state="open", overrides={})
        cloud = WaNumber(label="Cloud", phone_number_id="999", channel="cloud", webhook_token="c", overrides={})
        s.add_all([line, cloud])
        await s.commit()
        L, C = line.id, cloud.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        print("configuração")
        d = (await http.get(f"/api/crm/numbers/{L}/followup", headers=H)).json()
        check("vem desligado, com sugestões", d["enabled"] is False and "vou pensar" in d["keywords"] and len(d["steps"]) == 2, d)
        body = {"enabled": True, "keywords": ["me chama semana que vem", "vou pensar"], "direction": "customer",
                "steps": [{"delay": 2, "unit": "days", "text": "Oi {nome}! Posso te ajudar a continuar?"},
                          {"delay": 3, "unit": "days", "text": "Oi {nome}, última chamada 🙂"}],
                "window_start": "00:00", "window_end": "23:59", "weekdays_only": False}
        r = await http.put(f"/api/crm/numbers/{L}/followup", headers=H, json=body)
        check("salva", r.status_code == 200 and r.json()["enabled"] is True, r.text)
        for bad, why in (({**body, "steps": []}, "ligado sem mensagem"),
                         ({**body, "steps": [{"delay": 0, "unit": "days", "text": "x"}]}, "atraso zero"),
                         ({**body, "steps": [{"delay": 1, "unit": "anos", "text": "x"}]}, "unidade"),
                         ({**body, "window_start": "20:00", "window_end": "08:00"}, "janela invertida"),
                         ({**body, "keywords": []}, "ligado sem frase")):
            r = await http.put(f"/api/crm/numbers/{L}/followup", headers=H, json=bad)
            check(f"recusa {why}", r.status_code == 400, r.text)
        r = await http.get(f"/api/crm/numbers/{L}/followup")
        check("sem login: 401", r.status_code == 401)

        print("cliente pede pra retornar")
        await msg(L, "5531900000001", "Oi, quero saber o valor")
        await msg(L, "5531900000001", "Tudo certo, sai em R$ 500", from_me=True)
        await msg(L, "5531900000001", "Vou pensar e te aviso, pode ser?")
        c = await contact("5531900000001")
        ts = await tasks(c.id)
        check("lead foi pra coluna Follow-up", c.stage == "followup", c.stage)
        check("2 mensagens programadas", [t.status for t in ts] == ["pending", "pending"], [t.status for t in ts])
        check("texto com o primeiro nome", ts[0].text == "Oi Maria! Posso te ajudar a continuar?", ts[0].text)
        gap = (ts[1].due_at - ts[0].due_at).total_seconds() / 86400
        check("segunda 3 dias depois da primeira", round(gap) == 3, gap)
        async with SessionLocal() as s:
            n = len((await s.execute(select(Conversion))).scalars().all())
        check("não dispara evento de conversão", n == 0, n)

        print("envio na hora certa")
        now = datetime.now(timezone.utc)
        r = await followup.tick(now)
        check("nada antes da hora", r["sent"] == 0 and not sent, r)
        r = await followup.tick(now + timedelta(days=2, minutes=1))
        ts = await tasks(c.id)
        check("1ª mensagem enviada no dia 2", r["sent"] == 1 and sent[-1] == ("5531900000001", ts[0].text)
              and ts[0].status == "sent" and ts[1].status == "pending", (r, sent))

        print("a própria mensagem voltando pelo webhook não reinicia nada")
        async with SessionLocal() as s:
            number = await s.get(WaNumber, L)
            p = build_simulated_payload(instance="loja", wa_id="5531900000001", name="", text=ts[0].text,
                                        ctwa_clid=None, ad_id=None, source_url=None, from_me=True)
            p["data"]["key"]["id"] = "FU1"
            await ingest_event(s, p, number)
        check("segue com 1 pendente", [t.status for t in await tasks(c.id)] == ["sent", "pending"])

        print("cliente respondeu: para")
        await msg(L, "5531900000001", "Oi! Vamos fechar sim")
        ts = await tasks(c.id)
        check("pendente cancelado", ts[1].status == "canceled" and "respondeu" in ts[1].reason, (ts[1].status, ts[1].reason))
        r = await followup.tick(now + timedelta(days=30))
        check("nada mais sai", r["sent"] == 0)

        print("lead saiu da coluna: para")
        await msg(L, "5531900000002", "me chama semana que vem")
        c2 = await contact("5531900000002")
        await http.patch(f"/api/crm/contacts/{c2.id}", headers=H, json={"stage": "conversando"})
        n0 = len(sent)
        r = await followup.tick(now + timedelta(days=30))
        ts = await tasks(c2.id)
        check("moveu de coluna: cancela e não envia", len(sent) == n0 and all(t.status == "canceled" for t in ts), [t.status for t in ts])

        print("frase com a configuração desligada")
        async with SessionLocal() as s:
            cfg_off = await s.get(WaNumber, L)
            cfg_off.overrides = {**cfg_off.overrides, "followup": {**cfg_off.overrides["followup"], "enabled": False}}
            await s.commit()
        await msg(L, "5531900000004", "vou pensar")
        c4 = await contact("5531900000004")
        check("desligado: não programa", c4.stage != "followup" and await tasks(c4.id) == [])

        print("manual pelo painel")
        r = await http.post(f"/api/crm/contacts/{c4.id}/followup", headers=H)
        check("inicia à mão (mesmo desligado para frases)", r.status_code == 200 and r.json()["active"]
              and len(r.json()["tasks"]) == 2 and r.json()["stage"] == "followup", r.text)
        r = await http.delete(f"/api/crm/contacts/{c4.id}/followup", headers=H)
        check("cancela à mão", r.json()["active"] is False and all(t["status"] == "canceled" for t in r.json()["tasks"]))
        async with SessionLocal() as s:
            won = Contact(wa_id="5531900000005", wa_number_id=L, utm={}, stage="fechado")
            s.add(won)
            await s.commit()
            W = won.id
        r = await http.post(f"/api/crm/contacts/{W}/followup", headers=H)
        check("lead fechado não entra em follow-up", r.status_code == 400)

        print("linha desconectada")
        async with SessionLocal() as s:
            ln = await s.get(WaNumber, L)
            ln.evo_state = "close"
            await s.commit()
        await http.post(f"/api/crm/contacts/{c4.id}/followup", headers=H)
        n0 = len(sent)
        await followup.tick(now + timedelta(days=30))
        ts = [t for t in await tasks(c4.id) if t.status != "canceled"]
        check("não envia e mostra o motivo", len(sent) == n0 and ts and ts[0].status == "error"
              and "desconectada" in ts[0].reason, [(t.status, t.reason) for t in ts])

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
