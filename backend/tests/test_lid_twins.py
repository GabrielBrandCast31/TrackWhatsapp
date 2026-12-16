"""Mesma conversa por telefone e por LID virando dois contatos — e o 500 no
"buscar mensagens" que isso causava. Sem rede:

    cd backend && ./.venv/bin/python tests/test_lid_twins.py
"""
import asyncio, os, pathlib, sys, tempfile
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'lid.db'}"

from sqlalchemy import func, select

from app import crm, dedupe
from app.db import SessionLocal, init_db
from app.ingest import upsert_contact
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


LID = "124198122975258"
PHONE = "556295281600"


def row(wamid, text, from_me=False, ts=1797258315):
    return {"key": {"id": wamid, "fromMe": from_me, "remoteJid": f"{LID}@lid"}, "messageType": "conversation",
            "message": {"conversation": text}, "messageTimestamp": ts}


async def count(model, *where):
    async with SessionLocal() as s:
        return (await s.execute(select(func.count(model.id)).where(*where))).scalar()


async def main():
    await init_db()
    async with SessionLocal() as s:
        line = WaNumber(label="Clínica", phone_number_id="evo:c", channel="evolution", evo_instance="c",
                        webhook_token="t", overrides={})
        s.add(line)
        await s.commit()
        L = line.id

    async def fake_find(cfg, jid, limit=60):
        return [row("AC6670", "Na quinta"), row("A560", "Perfeito", True), row("NOVA1", "Mensagem nova")]

    async def fake_first(cfg, jid):
        return []

    evolution.find_messages, evolution.find_first_messages = fake_find, fake_first

    print("caso da produção: telefone (com o LID) + gêmeo só-LID com as mensagens")
    async with SessionLocal() as s:
        lid_only = Contact(wa_id=LID, wa_lid=LID, wa_number_id=L, utm={}, origin="sync", stage="agendado")
        phone = Contact(wa_id=PHONE, wa_lid=LID, phone_e164="+" + PHONE, wa_number_id=L, utm={},
                        origin="sync", name="Luciene Silva")
        s.add_all([lid_only, phone])
        await s.flush()
        s.add_all([Message(contact_id=lid_only.id, wamid="AC6670", direction="in", body="Na quinta",
                           sent_at=datetime.now(timezone.utc)),
                   Message(contact_id=lid_only.id, wamid="A560", direction="out", body="Perfeito",
                           sent_at=datetime.now(timezone.utc))])
        await s.commit()
        phone_id, lid_id = phone.id, lid_only.id

    async with SessionLocal() as s:
        number = await s.get(WaNumber, L)
        contact = await s.get(Contact, phone_id)
        try:
            res = await crm.sync_messages(s, number, {}, contact)
            check("buscar mensagens não quebra mais", True)
        except Exception as exc:  # noqa: BLE001
            res = {}
            check("buscar mensagens não quebra mais", False, repr(exc))
    check("só a mensagem nova foi gravada", res.get("saved") == 1, res)
    check("sync de mensagens sozinho não apaga contato", await count(Contact, Contact.id == lid_id) == 1)

    print("junção do gêmeo")
    async with SessionLocal() as s:
        c = await s.get(Contact, phone_id)
        n = await dedupe.absorb_lid_twins(s, c)
        await s.commit()
    check("gêmeo só-LID juntado", n == 1 and await count(Contact, Contact.id == lid_id) == 0)
    check("as mensagens antigas vieram junto", await count(Message, Message.contact_id == phone_id) == 3)
    async with SessionLocal() as s:
        c = await s.get(Contact, phone_id)
    check("etapa do gêmeo (mais avançada) preservada", c.stage == "agendado", c.stage)

    print("wamid gravado em outro contato que não é gêmeo: pula, sem 500")
    async with SessionLocal() as s:
        other = Contact(wa_id="5511900000001", wa_number_id=L, utm={})
        s.add(other)
        await s.flush()
        s.add(Message(contact_id=other.id, wamid="X1", direction="in", body="x", sent_at=datetime.now(timezone.utc)))
        third = Contact(wa_id="5511900000002", wa_number_id=L, utm={})
        s.add(third)
        await s.commit()
        third_id = third.id

    async def find_x(cfg, jid, limit=60):
        return [row("X1", "x"), row("X2", "y")]

    evolution.find_messages = find_x
    async with SessionLocal() as s:
        res = await crm.sync_messages(s, await s.get(WaNumber, L), {}, await s.get(Contact, third_id))
    check("mensagem de outro contato é ignorada", res.get("saved") == 1, res)

    print("mensagem só por LID vai pro contato do telefone que já conhece o LID")
    async with SessionLocal() as s:
        s.add(Contact(wa_id="5562900000003", wa_lid="999000111", phone_e164="+5562900000003", wa_number_id=L,
                      utm={}, origin="sync"))
        await s.commit()
    async with SessionLocal() as s:
        contact, created = await upsert_contact(s, "999000111", None, {}, None, L, lid="999000111")
        await s.commit()
    check("webhook não cria gêmeo só-LID", not created and contact.wa_id == "5562900000003")
    async with SessionLocal() as s:
        c2, created2 = await crm._upsert(s, L, "999000111", "999000111")
        await s.commit()
    check("sync da agenda não cria gêmeo só-LID", not created2 and c2.wa_id == "5562900000003")

    print("o LID chega depois no contato do telefone: junta na hora")
    async with SessionLocal() as s:
        s.add(Contact(wa_id="666000444", wa_lid="666000444", wa_number_id=L, utm={}, origin="sync"))
        s.add(Contact(wa_id="5562900000006", phone_e164="+5562900000006", wa_number_id=L, utm={}, origin="sync"))
        await s.commit()
    async with SessionLocal() as s:
        contact, created = await upsert_contact(s, "5562900000006", None, {}, None, L, lid="666000444")
        await s.commit()
    check("webhook junta o gêmeo", not created and await count(Contact, Contact.wa_id == "666000444") == 0)
    async with SessionLocal() as s:
        s.add(Contact(wa_id="555000777", wa_lid="555000777", wa_number_id=L, utm={}, origin="sync"))
        s.add(Contact(wa_id="5562900000007", phone_e164="+5562900000007", wa_number_id=L, utm={}, origin="sync"))
        await s.commit()
    async with SessionLocal() as s:
        await crm._upsert(s, L, "5562900000007", "555000777")
        await s.commit()
    check("sync da agenda junta o gêmeo", await count(Contact, Contact.wa_id == "555000777") == 0)

    print("junção em lote (startup)")
    async with SessionLocal() as s:
        s.add(Contact(wa_id="777000333", wa_lid="777000333", wa_number_id=L, utm={}, origin="sync"))
        s.add(Contact(wa_id="5562900000005", wa_lid="777000333", phone_e164="+5562900000005", wa_number_id=L,
                      utm={}, origin="sync"))
        await s.commit()
    async with SessionLocal() as s:
        n = await dedupe.merge_lid_duplicates(s)
    check("startup juntou 1 par", n == 1 and await count(Contact, Contact.wa_id == "777000333") == 0, n)
    async with SessionLocal() as s:
        check("startup é idempotente", await dedupe.merge_lid_duplicates(s) == 0)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
