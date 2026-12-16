"""Regra de palavra-chave do orcamento: "💰 Valor total: R$ 380,00" dispara o evento com
o valor, move o lead para "Orcamento enviado" e grava o valor do orcamento. Sem rede:

    cd backend && ./.venv/bin/python tests/test_quote_rule.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'quote.db'}"

from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.evolution_ingest import build_simulated_payload, ingest_event
from app.models import Contact, Conversion, KeywordRule, WaNumber
from app.services import rules

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


QUOTE = "Segue o orçamento:\n- Instalação R$ 120,00\n- Peças R$ 260,00\n💰 Valor total: R$ 380,00"
seq = 0


async def send(number_id, wa_id, text, from_me, clid=None):
    global seq
    seq += 1
    async with SessionLocal() as s:
        number = await s.get(WaNumber, number_id)
        p = build_simulated_payload(instance="loja", wa_id=wa_id, name="Lead", text=text, ctwa_clid=clid,
                                    ad_id="AD1" if clid else None, source_url=None, from_me=from_me)
        p["data"]["key"]["id"] = f"MSG{seq}"
        return await ingest_event(s, p, number)


async def main():
    print("leitura do valor")
    rule = {"keyword": "valor total", "match_mode": "broad", "direction": "attendant",
            "event_name": "orcamentoEnviado", "value_mode": "extract"}
    check("só a linha do total", rules.evaluate(rule, "💰 Valor total: R$ 380,00", "attendant")["value"] == 380.0)
    check("orçamento com itens: pega o total, não o 1º item", rules.evaluate(rule, QUOTE, "attendant")["value"] == 380.0)
    check("milhar", rules.evaluate(rule, "💰 Valor total: R$ 1.380,50", "attendant")["value"] == 1380.5)
    check("sem palavra-chave: não dispara", not rules.evaluate(rule, "Peças R$ 260,00", "attendant")["fires"])
    check("nome do evento personalizado aceito", rules.event_name_error("orcamentoEnviado") is None)

    await init_db()
    async with SessionLocal() as s:
        line = WaNumber(label="Loja", phone_number_id="evo:loja", channel="evolution", evo_instance="loja",
                        webhook_token="t", overrides={"crm_funnel": {"preset": "servicos"}})
        s.add(line)
        await s.flush()
        s.add(KeywordRule(wa_number_id=line.id, event_name="orcamentoEnviado", keyword="valor total",
                          match_mode="broad", direction="attendant", value_mode="extract",
                          require_attribution=True, once_per_contact=True, set_stage="agendado"))
        await s.commit()
        L = line.id

    print("lead de anúncio")
    await send(L, "5531911110001", "Oi, quero um orçamento", False, clid="CLID1")
    await send(L, "5531911110001", QUOTE, True)
    async with SessionLocal() as s:
        c = (await s.execute(select(Contact).where(Contact.wa_id == "5531911110001"))).scalars().one()
        convs = (await s.execute(select(Conversion).where(Conversion.contact_id == c.id))).scalars().all()
    check("moveu para Orçamento enviado", c.stage == "agendado", c.stage)
    check("valor do orçamento gravado (aparece no kanban)", c.quote_value == 380.0, c.quote_value)
    check("disparou orcamentoEnviado com R$ 380", [(v.event_name, v.value, v.source) for v in convs]
          == [("orcamentoEnviado", 380.0, "rule")], [(v.event_name, v.value) for v in convs])

    print("segundo orçamento para o mesmo lead")
    await send(L, "5531911110001", "💰 Valor total: R$ 450,00", True)
    async with SessionLocal() as s:
        c = (await s.execute(select(Contact).where(Contact.wa_id == "5531911110001"))).scalars().one()
        n = len((await s.execute(select(Conversion).where(Conversion.contact_id == c.id))).scalars().all())
    check("evento não repete (uma vez por lead)", n == 1, n)
    check("valor do orçamento atualizado para o novo", c.quote_value == 450.0, c.quote_value)

    print("lead sem anúncio")
    await send(L, "5531911110002", "Oi", False)
    await send(L, "5531911110002", "💰 Valor total: R$ 99,90", True)
    async with SessionLocal() as s:
        c = (await s.execute(select(Contact).where(Contact.wa_id == "5531911110002"))).scalars().one()
        n = len((await s.execute(select(Conversion).where(Conversion.contact_id == c.id))).scalars().all())
    check("move e grava o valor mesmo sem anúncio", c.stage == "agendado" and c.quote_value == 99.9, (c.stage, c.quote_value))
    check("evento não sai sem ctwa_clid (regra exige atribuição)", n == 0, n)

    print("mensagem do cliente com o mesmo texto")
    await send(L, "5531911110003", "Oi", False, clid="CLID3")
    await send(L, "5531911110003", "o valor total ficou R$ 10?", False)
    async with SessionLocal() as s:
        c = (await s.execute(select(Contact).where(Contact.wa_id == "5531911110003"))).scalars().one()
    check("cliente escrevendo não dispara (regra é do atendente)", c.stage != "agendado" and not c.quote_value, c.stage)

    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


asyncio.run(main())
