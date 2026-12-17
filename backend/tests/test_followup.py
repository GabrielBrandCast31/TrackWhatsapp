"""Follow-up programado em dois tipos: retorno combinado ("me chama semana que vem")
e follow-up de quem parou de responder. Leva o lead pra coluna Follow-up, nao
dispara conversao, para quando o cliente responde ou o lead muda de etapa. Sem rede:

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


async def msg(number_id, wa_id, text, from_me=False, at=None, wamid=None):
    global seq
    seq += 1
    async with SessionLocal() as s:
        number = await s.get(WaNumber, number_id)
        p = build_simulated_payload(instance="loja", wa_id=wa_id, name="Maria Souza", text=text, ctwa_clid=None,
                                    ad_id=None, source_url=None, from_me=from_me)
        p["data"]["key"]["id"] = wamid or f"M{seq}"
        if at is not None:
            p["data"]["messageTimestamp"] = int(at.timestamp())
        return await ingest_event(s, p, number)


async def contact(wa_id):
    async with SessionLocal() as s:
        return (await s.execute(select(Contact).where(Contact.wa_id == wa_id))).scalars().one()


async def tasks(cid):
    async with SessionLocal() as s:
        return (await s.execute(select(FollowupTask).where(FollowupTask.contact_id == cid)
                                .order_by(FollowupTask.id))).scalars().all()


async def set_cfg(number_id, **changes):
    async with SessionLocal() as s:
        n = await s.get(WaNumber, number_id)
        cfg = followup.config(n.overrides)
        for path, value in changes.items():
            kind, key = path.split("__")
            cfg[kind][key] = value
        n.overrides = {**n.overrides, "followup": cfg}
        await s.commit()


async def main():
    print("janela de envio")
    cfg = {**followup.DEFAULTS, "window_start": "08:00", "window_end": "20:00", "weekdays_only": True}
    sat_night = datetime(2026, 12, 19, 22, 0, tzinfo=TZ)  # sábado 22h
    fit = followup.fit_window(sat_night, cfg).astimezone(TZ)
    check("fora do horário e fim de semana → segunda 08:00", (fit.weekday(), fit.hour, fit.minute) == (0, 8, 0), fit)
    early = followup.fit_window(datetime(2026, 12, 16, 6, 30, tzinfo=TZ), cfg).astimezone(TZ)
    check("cedo demais → 08:00 do mesmo dia", (early.day, early.hour) == (16, 8), early)

    print("config no formato antigo vira retorno")
    legacy = followup.config({"followup": {"enabled": True, "keywords": ["vou pensar"], "direction": "any",
                                           "steps": [{"delay": 2, "unit": "days", "text": "oi"}],
                                           "window_start": "09:00", "window_end": "18:00", "weekdays_only": True}})
    check("retorno herdou frases, mensagens e janela",
          legacy["retorno"]["enabled"] and legacy["retorno"]["keywords"] == ["vou pensar"]
          and legacy["retorno"]["direction"] == "any" and legacy["window_start"] == "09:00"
          and legacy["sem_resposta"]["enabled"] is False, legacy)

    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
        line = WaNumber(label="Loja", phone_number_id="evo:loja", channel="evolution", evo_instance="loja",
                        webhook_token="t", evo_state="open", overrides={})
        cloud = WaNumber(label="Cloud", phone_number_id="999", channel="cloud", webhook_token="c", overrides={})
        s.add_all([line, cloud])
        await s.commit()
        L = line.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}

        # conversa antiga: o atendente falou por último ANTES de ligar o follow-up
        await msg(L, "5531900000009", "Oi, quero orçamento")
        await msg(L, "5531900000009", "Claro! Sai em R$ 300", from_me=True)
        async with SessionLocal() as s:
            old = (await s.execute(select(Contact).where(Contact.wa_id == "5531900000009"))).scalars().one()
            old.stage = "conversando"
            old.last_message_at = datetime.now(timezone.utc) - timedelta(days=5)
            await s.commit()

        print("configuração")
        d = (await http.get(f"/api/crm/numbers/{L}/followup", headers=H)).json()
        check("os dois vêm desligados, com sugestões",
              d["retorno"]["enabled"] is False and "vou pensar" in d["retorno"]["keywords"]
              and d["sem_resposta"]["enabled"] is False and len(d["sem_resposta"]["steps"]) == 3
              and d["sem_resposta"]["stages"] == ["conversando", "agendado"], d)
        body = {"window_start": "00:00", "window_end": "23:59", "weekdays_only": False,
                "retorno": {"enabled": True, "keywords": ["me chama semana que vem", "vou pensar"],
                            "direction": "customer", "move_stage": True,
                            "steps": [{"delay": 7, "unit": "days", "text": "Oi {nome}! Combinamos de retomar."}]},
                "sem_resposta": {"enabled": True, "stages": ["conversando", "agendado"], "move_stage": True,
                                 "steps": [{"delay": 1, "unit": "days", "text": "Oi {nome}, viu minha mensagem?"},
                                           {"delay": 2, "unit": "days", "text": "Oi {nome}, última chamada 🙂"}]}}
        r = await http.put(f"/api/crm/numbers/{L}/followup", headers=H, json=body)
        since = r.json()["sem_resposta"]["since"] if r.status_code == 200 else None
        check("salva os dois e marca desde quando vale o follow-up", r.status_code == 200 and since, r.text)
        r = await http.put(f"/api/crm/numbers/{L}/followup", headers=H, json=body)
        check("salvar de novo mantém a data de início", r.json()["sem_resposta"]["since"] == since)
        ret, sil = body["retorno"], body["sem_resposta"]
        for bad, why in (({**body, "retorno": {**ret, "steps": []}}, "retorno ligado sem mensagem"),
                         ({**body, "retorno": {**ret, "keywords": []}}, "retorno ligado sem frase"),
                         ({**body, "sem_resposta": {**sil, "stages": []}}, "follow-up ligado sem etapa"),
                         ({**body, "sem_resposta": {**sil, "steps": [{"delay": 0, "unit": "days", "text": "x"}]}},
                          "atraso zero"),
                         ({**body, "retorno": {**ret, "steps": [{"delay": 1, "unit": "anos", "text": "x"}]}}, "unidade"),
                         ({**body, "window_start": "20:00", "window_end": "08:00"}, "janela invertida")):
            r = await http.put(f"/api/crm/numbers/{L}/followup", headers=H, json=bad)
            check(f"recusa {why}", r.status_code == 400, r.text)
        r = await http.get(f"/api/crm/numbers/{L}/followup")
        check("sem login: 401", r.status_code == 401)

        now = datetime.now(timezone.utc)

        print("retorno: cliente pede pra chamar depois")
        await msg(L, "5531900000001", "Oi, quero saber o valor")
        await msg(L, "5531900000001", "Tudo certo, sai em R$ 500", from_me=True)
        await msg(L, "5531900000001", "Vou pensar e te aviso, pode ser?")
        c = await contact("5531900000001")
        ts = await tasks(c.id)
        check("lead foi pra coluna Follow-up", c.stage == "followup", c.stage)
        check("retorno programado pra 7 dias", len(ts) == 1 and ts[0].kind == "retorno" and ts[0].status == "pending"
              and round((ts[0].due_at.replace(tzinfo=timezone.utc) - now).total_seconds() / 86400) == 7,
              [(t.kind, t.status, t.due_at) for t in ts])
        check("texto com o primeiro nome", ts[0].text == "Oi Maria! Combinamos de retomar.", ts[0].text)
        await msg(L, "5531900000001", "ok, obrigada!")
        check("'ok, obrigada' logo depois do pedido não cancela", (await tasks(c.id))[0].status == "pending")
        async with SessionLocal() as s:
            n = len((await s.execute(select(Conversion))).scalars().all())
        check("não dispara evento de conversão", n == 0, n)
        r = await http.get(f"/api/crm/contacts?number_id={L}", headers=H)
        card = next((x for x in r.json() if x["id"] == c.id), None) if r.status_code == 200 else None
        check("card do kanban mostra o próximo retorno", card and card["next_followup"]["kind"] == "retorno", r.text[:300])

        print("follow-up não começa em cima do retorno")
        r = await followup.tick(now + timedelta(days=2))
        check("lead com retorno pendente não entra no follow-up", r["started"] == 0 and r["sent"] == 0, r)
        r = await followup.tick(now + timedelta(days=7, minutes=1))
        check("retorno enviado no dia 7", r["sent"] == 1 and sent[-1][0] == "5531900000001", (r, sent))

        print("retorno: cliente volta a falar depois de um tempo, cancela")
        await msg(L, "5531900000002", "me chama semana que vem")
        c2 = await contact("5531900000002")
        await msg(L, "5531900000002", "Na verdade já quero fechar", at=now + timedelta(hours=2))
        check("resposta horas depois cancela", (await tasks(c2.id))[0].status == "canceled")

        print("retorno: lead mudou de etapa, cancela")
        await msg(L, "5531900000003", "vou pensar")
        c3 = await contact("5531900000003")
        await http.patch(f"/api/crm/contacts/{c3.id}", headers=H, json={"stage": "conversando"})
        n0 = len(sent)
        await followup.tick(now + timedelta(days=8))
        check("moveu de coluna: cancela e não envia",
              len(sent) == n0 and all(t.status == "canceled" for t in await tasks(c3.id)))

        print("follow-up: cliente parou de responder")
        await msg(L, "5531900000004", "Quanto custa?")
        await msg(L, "5531900000004", "R$ 200, quer agendar?", from_me=True)
        c4 = await contact("5531900000004")
        async with SessionLocal() as s:
            x = await s.get(Contact, c4.id)
            x.stage = "conversando"
            await s.commit()
        r = await followup.tick(now + timedelta(hours=20))
        check("antes de 1 dia: nada", r["started"] == 0 and await tasks(c4.id) == [], r)
        n0 = len(sent)
        r = await followup.tick(now + timedelta(days=1, minutes=1))
        ts = await tasks(c4.id)
        c4 = await contact("5531900000004")
        check("com 1 dia de silêncio: começa e já manda a 1ª", r["started"] >= 1 and ts and ts[0].kind == "sem_resposta"
              and ts[0].status == "sent" and ts[1].status == "pending" and sent[-1] == ("5531900000004", "Oi Maria, viu minha mensagem?"),
              (r, [(t.kind, t.status) for t in ts], sent[n0:]))
        check("lead foi pra Follow-up", c4.stage == "followup", c4.stage)
        check("conversa antiga (antes de ligar) fica de fora", await tasks(old.id) == [])
        # a própria mensagem volta pelo webhook como do atendente
        await msg(L, "5531900000004", ts[0].text, from_me=True, wamid=ts[0].wamid)
        r = await followup.tick(now + timedelta(days=1, minutes=5))
        check("não começa outra sequência no mesmo silêncio", len(await tasks(c4.id)) == 2, r)
        await followup.tick(now + timedelta(days=3, minutes=2))
        await followup.tick(now + timedelta(days=30))
        check("sequência termina e não recomeça", [t.status for t in await tasks(c4.id)] == ["sent", "sent"])

        print("follow-up: cliente respondeu, para")
        await msg(L, "5531900000005", "Oi")
        await msg(L, "5531900000005", "Olá! Posso ajudar?", from_me=True)
        c5 = await contact("5531900000005")
        async with SessionLocal() as s:
            (await s.get(Contact, c5.id)).stage = "agendado"
            await s.commit()
        await followup.tick(now + timedelta(days=1, minutes=1))
        await msg(L, "5531900000005", "Desculpa a demora, quero sim")
        ts = await tasks(c5.id)
        check("pendente cancelado na resposta", ts and ts[-1].status == "canceled" and "respondeu" in ts[-1].reason,
              [(t.status, t.reason) for t in ts])

        print("follow-up sem mover de coluna")
        await set_cfg(L, sem_resposta__move_stage=False)
        await msg(L, "5531900000006", "Oi")
        await msg(L, "5531900000006", "Te mandei a proposta", from_me=True)
        c6 = await contact("5531900000006")
        async with SessionLocal() as s:
            (await s.get(Contact, c6.id)).stage = "agendado"
            await s.commit()
        await followup.tick(now + timedelta(days=1, minutes=1))
        c6 = await contact("5531900000006")
        ts = await tasks(c6.id)
        check("continua em agendado e envia", c6.stage == "agendado" and ts and ts[0].status == "sent", (c6.stage, ts))

        print("etapa fora da lista")
        await msg(L, "5531900000007", "Oi")
        await msg(L, "5531900000007", "Oi! tudo bem?", from_me=True)
        c7 = await contact("5531900000007")
        await followup.tick(now + timedelta(days=2))
        check("lead em 'novo' não entra (só conversando/agendado)", (await contact("5531900000007")).stage == "novo"
              and await tasks(c7.id) == [])

        print("painel do lead")
        due = (datetime.now(TZ) + timedelta(days=3)).replace(hour=10, minute=0, second=0, microsecond=0)
        r = await http.post(f"/api/crm/contacts/{c7.id}/followup/retorno", headers=H,
                            json={"due_at": due.strftime("%Y-%m-%dT%H:%M"), "text": "Oi {nome}, como combinado!"})
        t = r.json()["tasks"][-1] if r.status_code == 200 else {}
        check("agenda retorno com data e hora", r.status_code == 200 and t.get("kind") == "retorno"
              and datetime.fromisoformat(t["due_at"]).astimezone(TZ).hour == 10 and t["text"] == "Oi Maria, como combinado!"
              and r.json()["stage"] == "followup", r.text)
        r = await http.post(f"/api/crm/contacts/{c7.id}/followup/retorno", headers=H,
                            json={"due_at": "2020-01-01T10:00", "text": "x"})
        check("recusa data no passado", r.status_code == 400, r.text)
        r = await http.post(f"/api/crm/contacts/{c7.id}/followup", headers=H, json={"kind": "sem_resposta"})
        check("inicia o follow-up à mão (troca o retorno)", r.status_code == 200
              and [x["kind"] for x in r.json()["tasks"] if x["status"] == "pending"] == ["sem_resposta", "sem_resposta"], r.text)
        r = await http.delete(f"/api/crm/contacts/{c7.id}/followup", headers=H)
        check("cancela à mão", r.json()["active"] is False)
        async with SessionLocal() as s:
            won = Contact(wa_id="5531900000008", wa_number_id=L, utm={}, stage="fechado")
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
        await http.post(f"/api/crm/contacts/{c7.id}/followup", headers=H, json={"kind": "sem_resposta"})
        n0 = len(sent)
        await followup.tick(now + timedelta(days=30))
        ts = [t for t in await tasks(c7.id) if t.status != "canceled"]
        check("não envia e mostra o motivo", len(sent) == n0 and ts and ts[0].status == "error"
              and "desconectada" in ts[0].reason, [(t.status, t.reason) for t in ts])

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
