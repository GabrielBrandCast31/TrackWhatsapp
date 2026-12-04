"""Busca nas conversas do CRM.

Duas buscas, sobre as mesmas mensagens gravadas:

* por palavra-chave (`keyword`), como a do WhatsApp Web: o texto digitado e
  procurado em todas as mensagens das conversas que o usuario enxerga — em
  todas as campanhas, sem o filtro de origem da tela —, sem diferenciar
  maiusculas nem acentos ("orcamento" acha "Orçamento"). Volta as conversas
  cujo nome/telefone/nota bate e cada mensagem que bate, com o trecho.
* por IA (`ai`): a pergunta em linguagem natural ("quem pediu preço de
  implante essa semana?") vira termos de busca, os candidatos sao separados
  por esses termos e a IA le os trechos para dizer quais conversas respondem
  a pergunta e por que. Sem IA (chave ausente ou falha), cai na busca pelas
  palavras da pergunta.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import access, form_ai
from app.models import Contact, Message

log = logging.getLogger(__name__)

MAX_MESSAGES = 120
MAX_CONTACTS = 40
AI_CANDIDATES = 40
AI_SNIPPETS = 5

# acentos que o lower() do SQLite nao conhece em maiuscula entram nos dois casos
_ACCENTS = {
    "a": "áàâãäÁÀÂÃÄ", "e": "éèêëÉÈÊË", "i": "íìîïÍÌÎÏ", "o": "óòôõöÓÒÔÕÖ",
    "u": "úùûüÚÙÛÜ", "c": "çÇ", "n": "ñÑ",
}

STOPWORDS = set(
    "a o as os um uma uns umas de do da dos das no na nos nas em por para pra pro com sem que quem qual "
    "quais quando onde como e ou se me te lhe nos eles elas ele ela eu voce voces isso isto esse essa este "
    "esta aquele aquela ja mais muito pouco foi era ser ter tem tinha sobre ate apos entre lead leads "
    "conversa conversas cliente clientes pessoa pessoas alguem algum alguma mensagem mensagens falou "
    "disse perguntou pediu quer queria semana hoje ontem mes dia dias ano".split()
)


def fold(text: str) -> str:
    """Minusculo e sem acento, para comparar como o WhatsApp compara."""
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def _folded(col):
    expr = func.lower(col)
    for plain, accented in _ACCENTS.items():
        for ch in accented:
            expr = func.replace(expr, ch, plain)
    return expr


def _like(col, term: str):
    term = fold(term).replace("\\", "").replace("%", "").replace("_", " ")
    return _folded(col).like(f"%{term}%")


def snippet(body: str, term: str, width: int = 140) -> str:
    """Trecho em volta da primeira ocorrencia, como a lista de resultados do WhatsApp."""
    text = re.sub(r"\s+", " ", body or "").strip()
    pos = fold(text).find(fold(term)) if term else -1
    if pos < 0 or len(text) <= width:
        return text[:width] + ("…" if len(text) > width else "")
    start = max(0, pos - width // 3)
    end = min(len(text), start + width)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _is_placeholder(body: str | None) -> bool:
    return not body or bool(re.fullmatch(r"\[\w+\]", body.strip()))


def _scope(stmt, number_id: int | None):
    return access.scope(stmt, Contact.wa_number_id, number_id)


async def keyword(session: AsyncSession, q: str, number_id: int | None) -> dict:
    """Conversas e mensagens que contem `q`. `number_id` None = todas as linhas do usuario."""
    q = (q or "").strip()[:200]
    if len(fold(q).strip()) < 2:
        return {"q": q, "contacts": [], "messages": []}

    contacts_stmt = _scope(
        select(Contact).where(
            or_(_like(Contact.name, q), Contact.wa_id.ilike(f"%{q}%"), Contact.phone_e164.ilike(f"%{q}%"),
                _like(Contact.note, q))
        ),
        number_id,
    ).order_by(Contact.last_message_at.is_(None), desc(Contact.last_message_at)).limit(MAX_CONTACTS)
    contacts = (await session.execute(contacts_stmt)).scalars().all()

    msg_stmt = _scope(
        select(Message, Contact).join(Contact, Contact.id == Message.contact_id).where(_like(Message.body, q)),
        number_id,
    ).order_by(desc(Message.sent_at)).limit(MAX_MESSAGES * 2)
    rows = [(m, c) for m, c in (await session.execute(msg_stmt)).all() if not _is_placeholder(m.body)]
    rows = rows[:MAX_MESSAGES]
    return {
        "q": q,
        "contacts": contacts,
        "messages": [
            {
                "id": m.id, "contact_id": c.id, "direction": m.direction, "sent_at": m.sent_at,
                "snippet": snippet(m.body or "", q),
            }
            for m, c in rows
        ],
        "message_contacts": list({c.id: c for _, c in rows}.values()),
    }


# ---------------------------------------------------------------------------
# busca por IA
# ---------------------------------------------------------------------------

SYSTEM = (
    "Você ajuda uma equipe comercial a achar conversas de WhatsApp no CRM. Responda sempre em português "
    "do Brasil e só com JSON válido, sem texto fora dele."
)


def words_of(question: str) -> list[str]:
    """Palavras que valem a busca, sem as de ligacao."""
    out = []
    for w in re.findall(r"[\wÀ-ÿ$]+", question or ""):
        f = fold(w)
        if len(f) >= 3 and f not in STOPWORDS and w not in out:
            out.append(w)
    return out[:8]


def _plan_prompt(question: str, today: str) -> str:
    return (
        f"Hoje é {today}. Pergunta da equipe sobre as conversas:\n<<<\n{question}\n>>>\n\n"
        "Transforme em uma busca por palavras nas mensagens. Pense em como o LEAD escreveria no WhatsApp: "
        "variações, sinônimos, erros comuns e abreviações (ex.: preço → valor, quanto custa, qto, orçamento).\n"
        "Responda este JSON:\n"
        '{"termos": ["até 12 termos curtos de 1 a 3 palavras"], '
        '"dias": null ou o número de dias para trás se a pergunta falar de período, '
        '"quem": "lead" se for algo que o cliente escreveu, "equipe" se for algo que a equipe escreveu, ou "todos"}'
    )


def _rank_prompt(question: str, candidates: list[dict]) -> str:
    blocos = []
    for c in candidates:
        linhas = "\n".join(
            f"  [{m['id']}] {'LEAD' if m['direction'] == 'in' else 'EQUIPE'} {m['date']}: {m['text']}"
            for m in c["messages"]
        )
        blocos.append(f"Conversa {c['id']} — {c['name']} (etapa: {c['stage']})\n{linhas}")
    return (
        f"Pergunta da equipe:\n<<<\n{question}\n>>>\n\n"
        "Trechos das conversas candidatas (o número entre colchetes é o id da mensagem):\n\n"
        + "\n\n".join(blocos)
        + "\n\nEscolha só as conversas que respondem à pergunta, da mais para a menos relevante. "
        "Não invente conversas nem mensagens que não estão acima.\n"
        "Responda este JSON:\n"
        '{"resposta": "1 ou 2 frases respondendo à pergunta (quantas conversas, o padrão que apareceu)", '
        '"resultados": [{"conversa": id, "motivo": "frase curta do porquê", "mensagens": [ids das mensagens que provam]}]}'
    )


def _label(c: Contact) -> str:
    return c.name or c.phone_e164 or c.wa_id or f"#{c.id}"


async def _candidates(
    session: AsyncSession, terms: list[str], number_id: int | None, since: datetime | None, who: str,
) -> tuple[dict[int, Contact], dict[int, list[Message]]]:
    msgs_by_contact: dict[int, list[Message]] = {}
    contacts: dict[int, Contact] = {}
    if terms:
        stmt = _scope(
            select(Message, Contact).join(Contact, Contact.id == Message.contact_id)
            .where(or_(*[_like(Message.body, t) for t in terms])),
            number_id,
        )
        if since is not None:
            stmt = stmt.where(Message.sent_at >= since)
        if who in ("in", "out"):
            stmt = stmt.where(Message.direction == who)
        for m, c in (await session.execute(stmt.order_by(desc(Message.sent_at)).limit(1500))).all():
            if _is_placeholder(m.body):
                continue
            contacts[c.id] = c
            msgs_by_contact.setdefault(c.id, []).append(m)
    return contacts, msgs_by_contact


async def _recent(session: AsyncSession, number_id: int | None, since: datetime | None, skip: set[int], n: int):
    """Conversas mais recentes, para perguntas sem palavra marcante ("quem está mais quente?")."""
    stmt = _scope(select(Contact).where(Contact.last_message_at.is_not(None)), number_id)
    if since is not None:
        stmt = stmt.where(Contact.last_message_at >= since)
    if skip:
        stmt = stmt.where(Contact.id.not_in(skip))
    contacts = (await session.execute(stmt.order_by(desc(Contact.last_message_at)).limit(n))).scalars().all()
    out: dict[int, list[Message]] = {}
    for c in contacts:
        msgs = (
            await session.execute(
                select(Message).where(Message.contact_id == c.id).order_by(desc(Message.sent_at)).limit(8)
            )
        ).scalars().all()
        out[c.id] = [m for m in msgs if not _is_placeholder(m.body)]
    return contacts, out


def _short(m: Message) -> dict:
    return {
        "id": m.id, "direction": m.direction, "sent_at": m.sent_at,
        "date": m.sent_at.strftime("%d/%m") if m.sent_at else "",
        "text": re.sub(r"\s+", " ", m.body or "").strip()[:300],
    }


async def ai(session: AsyncSession, question: str, number_id: int | None) -> dict:
    """Busca por pergunta em linguagem natural. Devolve
    {"answer", "terms", "source": "ia"|"palavras", "results": [{contact, reason, messages}]}."""
    question = (question or "").strip()[:500]
    if len(question) < 3:
        raise ValueError("Escreva a pergunta — ex.: quem pediu orçamento essa semana?")
    now = datetime.now(timezone.utc)

    plan = None
    ai_error = None
    if form_ai.is_available():
        try:
            plan = form_ai._parse_json_object(
                await form_ai.generate_text(_plan_prompt(question, now.strftime("%d/%m/%Y")), SYSTEM)
            )
        except Exception as exc:  # noqa: BLE001
            ai_error = "IA indisponível no momento"
            log.warning("crm_search: IA indisponível no planejamento (%s)", exc)
    terms = []
    days = None
    who = "todos"
    if isinstance(plan, dict):
        terms = [str(t).strip()[:60] for t in (plan.get("termos") or []) if str(t).strip()][:12]
        try:
            days = int(plan["dias"]) if plan.get("dias") not in (None, "", "null") else None
        except (TypeError, ValueError):
            days = None
        who = {"lead": "in", "equipe": "out"}.get(str(plan.get("quem") or ""), "todos")
    words = words_of(question)
    terms = list(dict.fromkeys([*terms, *words]))[:16]
    since = now - timedelta(days=max(1, min(days, 365))) if days else None

    contacts, msgs = await _candidates(session, terms, number_id, since, who)
    # mais mencoes primeiro; empate, a conversa mais recente
    order = sorted(contacts, key=lambda cid: (-len(msgs[cid]), -(msgs[cid][0].sent_at.timestamp())))
    order = order[:AI_CANDIDATES]
    # pergunta sem palavra marcante: a IA olha as conversas recentes tambem
    if plan is not None and len(order) < 8:
        extra, extra_msgs = await _recent(session, number_id, since, set(order), 25)
        for c in extra:
            if extra_msgs.get(c.id):
                contacts[c.id] = c
                msgs[c.id] = extra_msgs[c.id]
                order.append(c.id)

    if plan is not None and order:
        cands = [
            {"id": cid, "name": _label(contacts[cid]), "stage": contacts[cid].stage,
             "messages": [_short(m) for m in sorted(msgs[cid][:AI_SNIPPETS], key=lambda m: m.sent_at)]}
            for cid in order
        ]
        try:
            ranked = form_ai._parse_json_object(await form_ai.generate_text(_rank_prompt(question, cands), SYSTEM))
        except Exception as exc:  # noqa: BLE001
            ranked = None
            ai_error = "IA indisponível no momento"
            log.warning("crm_search: IA indisponível na leitura (%s)", exc)
        if isinstance(ranked, dict) and isinstance(ranked.get("resultados"), list):
            by_id = {c["id"]: c for c in cands}
            results = []
            for r in ranked["resultados"]:
                try:
                    cid = int((r or {}).get("conversa"))
                except (TypeError, ValueError):
                    continue
                if cid not in by_id or any(x["contact"].id == cid for x in results):
                    continue
                known = {m["id"]: m for m in by_id[cid]["messages"]}
                proof = []
                for mid in (r.get("mensagens") or []):
                    try:
                        if int(mid) in known:
                            proof.append(known[int(mid)])
                    except (TypeError, ValueError):
                        continue
                results.append({
                    "contact": contacts[cid],
                    "reason": str(r.get("motivo") or "")[:300],
                    "messages": proof or by_id[cid]["messages"][-2:],
                })
            return {"answer": str(ranked.get("resposta") or "")[:600], "terms": terms, "source": "ia",
                    "results": results[:MAX_CONTACTS], "ai_error": None}

    # sem IA: as conversas com mais mencoes das palavras da pergunta
    if plan is None:
        contacts, msgs = await _candidates(session, words, number_id, None, "todos")
        order = sorted(contacts, key=lambda cid: (-len(msgs[cid]), -(msgs[cid][0].sent_at.timestamp())))
    used = terms if plan is not None else words
    results = []
    for cid in order:
        hits = [m for m in msgs[cid] if any(fold(t) in fold(m.body or "") for t in used)]
        found = [t for t in used if any(fold(t) in fold(m.body or "") for m in hits)]
        if not found:
            continue  # conversa recente que entrou so para a IA olhar
        results.append({
            "contact": contacts[cid],
            "reason": f"{len(hits)} mensagem(ns) com " + ", ".join(found)[:200],
            "messages": [_short(m) for m in sorted(hits[:3], key=lambda m: m.sent_at)],
        })
    results = results[:MAX_CONTACTS]
    answer = (
        f"{len(results)} conversa(s) mencionam {', '.join(used[:5])}." if results
        else "Nenhuma conversa encontrada para essa pergunta."
    )
    if plan is None:
        answer += " (IA indisponível: busca pelas palavras da pergunta.)"
    return {"answer": answer, "terms": used, "source": "ia" if plan is not None else "palavras",
            "results": results, "ai_error": ai_error}
