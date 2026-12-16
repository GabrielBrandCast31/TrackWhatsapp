"""Criacao e envio de um evento de conversao — caminho unico.

Tres lugares disparam evento: o botao na tela de Leads, a regra de palavra-chave
quando o atendente responde, e o disparo automatico no primeiro contato. Todos
passam por aqui, senao a diferenca entre eles vira bug de tracking silencioso.
"""

import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Contact, Conversion
from app.services.dispatch import dispatch_conversion, enabled_destinations
from app.services.meta_ads import OBJECTIVE_EVENT


async def fire_event(
    session: AsyncSession,
    cfg: dict,
    contact: Contact,
    *,
    event_name: str,
    value: float | None = None,
    currency: str | None = None,
    is_test: bool = False,
    note: str | None = None,
    source: str = "manual",
    rule_id: int | None = None,
    destinations: list[str] | None = None,
) -> Conversion:
    """Grava a conversao e manda pros destinos. Devolve a conversao ja com os envios.

    `event_name=OBJECTIVE_EVENT` troca o nome pelo evento que o objetivo da
    campanha do lead pede (Leads -> Lead, Vendas -> Purchase...).
    """
    if event_name == OBJECTIVE_EVENT:
        from app.campaigns import event_for_contact

        event_name, reason = await event_for_contact(session, cfg, contact)
        note = f"{note} — pelo {reason}" if note else f"Evento pelo objetivo — {reason}."

    conv = Conversion(
        contact_id=contact.id,
        event_name=event_name,
        event_id=f"wa-{contact.id}-{uuid.uuid4().hex[:12]}",
        value=value,
        currency=currency or cfg.get("default_currency") or "BRL",
        note=note,
        is_test=is_test,
        source=source,
        rule_id=rule_id,
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)

    await dispatch_conversion(session, cfg, conv, contact, destinations or enabled_destinations(cfg))
    # aviso no WhatsApp do dono da plataforma (super admin), se ligado
    from app import superadmin

    try:
        await superadmin.alert_conversion(session, conv)
    except Exception:  # noqa: BLE001 — aviso nunca derruba o disparo
        logging.getLogger(__name__).exception("aviso de evento nao agendado")
    return conv


async def already_fired(session: AsyncSession, contact_id: int, rule_id: int) -> bool:
    """Se essa regra ja disparou para esse contato — sustenta o 'uma vez por contato'."""
    count = (
        await session.execute(
            select(func.count(Conversion.id))
            .where(Conversion.contact_id == contact_id)
            .where(Conversion.rule_id == rule_id)
        )
    ).scalar_one()
    return bool(count)


# --- disparo ao fechar a venda no funil -------------------------------------

CLOSE_SOURCE = "etapa"   # Conversion.source dos eventos disparados pelo movimento no funil
DEFAULT_MQL_EVENT = "QualifiedLead"


def close_events_config(overrides: dict | None) -> dict:
    """O que sai quando o atendente move o lead para o fechamento (aba Rastreamento)."""
    raw = (overrides or {}).get("close_events") or {}
    name = str(raw.get("mql_event") or DEFAULT_MQL_EVENT).strip() or DEFAULT_MQL_EVENT
    return {
        "purchase": bool(raw.get("purchase", True)),
        "mql": bool(raw.get("mql", True)),
        "mql_event": name,
        # tambem dispara o MQL ao mover para a etapa de orcamento/proposta ("agendado")
        "mql_on_quote": bool(raw.get("mql_on_quote", False)),
    }


async def _has_event(session: AsyncSession, contact_id: int, event_name: str, source: str | None = None) -> bool:
    stmt = select(func.count(Conversion.id)).where(
        Conversion.contact_id == contact_id, Conversion.event_name == event_name, Conversion.is_test.is_(False)
    )
    if source:
        stmt = stmt.where(Conversion.source == source)
    return bool((await session.execute(stmt)).scalar_one())


async def fire_on_close(
    session: AsyncSession, cfg: dict, contact: Contact, overrides: dict | None, value: float | None
) -> list[Conversion]:
    """Lead movido A MAO para o fechamento: Purchase com o valor da venda e o evento de MQL.

    Sem duplicar: o Purchase do funil sai uma vez por lead (ir e voltar de etapa
    nao manda outra venda pro Meta) e o MQL so sai se o lead ainda nao tem um.
    Purchase so sai com valor — venda sem valor nao alimenta a otimizacao.
    """
    conf = close_events_config(overrides)
    fired: list[Conversion] = []
    if conf["mql"] and not await _has_event(session, contact.id, conf["mql_event"]):
        fired.append(
            await fire_event(
                session, cfg, contact, event_name=conf["mql_event"], source=CLOSE_SOURCE,
                note="Automático: lead movido para o fechamento no funil.",
            )
        )
    if conf["purchase"] and value and value > 0 and not await _has_event(session, contact.id, "Purchase", CLOSE_SOURCE):
        fired.append(
            await fire_event(
                session, cfg, contact, event_name="Purchase", value=value, source=CLOSE_SOURCE,
                note="Automático: venda fechada no funil, com o valor informado.",
            )
        )
    return fired


async def fire_on_quote(session: AsyncSession, cfg: dict, contact: Contact, overrides: dict | None) -> list[Conversion]:
    """Lead movido A MAO para a etapa de orcamento/proposta: o evento de MQL, se ligado.

    Mesmo nome e mesma regra do fechamento — uma vez por lead: quem ja tem o MQL
    (do orcamento, do formulario ou de outro caminho) nao recebe outro.
    """
    conf = close_events_config(overrides)
    if not conf["mql_on_quote"] or await _has_event(session, contact.id, conf["mql_event"]):
        return []
    return [
        await fire_event(
            session, cfg, contact, event_name=conf["mql_event"], source=CLOSE_SOURCE,
            note="Automático: lead movido para a etapa de orçamento/proposta no funil.",
        )
    ]
