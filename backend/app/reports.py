"""Relatorio comercial semanal: so os leads de anuncio, numa pagina pronta pro cliente.

Sai como HTML autossuficiente (CSS embutido, sem script de terceiros), feito para
abrir no navegador e "Salvar como PDF": numeros do periodo, funil com os nomes das
etapas do funil escolhido no kanban, origem dos leads, campanhas, dia a dia,
destaques e a lista de leads. O modelo segue o funil: clinica fala de agendamento e
comparecimento, servicos de orcamento, vendas de proposta, leilao de lance...

"Lead de anuncio" = o que o CRM ja classifica como Meta Ads (Click to WhatsApp) ou
Google Ads, mais quem chegou por link pago (UTM de Meta/Google ou medium pago,
como os formularios das campanhas de cadastro).
"""

from __future__ import annotations

import html
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import campaigns as campaigns_service
from app import funnel, numbers as numbers_service, settings_store
from app.attendance import TZ
from app.models import Contact, ConversationAnalysis, Conversion, FormResponse, LeadForm, WaNumber

_PAID_MEDIUMS = ("cpc", "ppc", "paid", "ads", "cpm", "display")
_AD_SOURCES = {"facebook", "fb", "instagram", "ig", "meta", "google", "googleads", "google_ads", "adwords",
               "youtube", "tiktok"}



def week_bounds(start: date | None) -> tuple[date, date]:
    """Semana do relatorio: `start` ate 6 dias depois; sem `start`, os ultimos 7 dias."""
    today = datetime.now(TZ).date()
    if start is None:
        start = today - timedelta(days=6)
    return start, start + timedelta(days=6)


def _utc_range(start: date, end: date) -> tuple[datetime, datetime]:
    lo = datetime.combine(start, time.min, TZ).astimezone(timezone.utc)
    hi = datetime.combine(end + timedelta(days=1), time.min, TZ).astimezone(timezone.utc)
    return lo, hi


def _aware(stamp: datetime | None) -> datetime | None:
    if stamp is None:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _local(stamp: datetime | None) -> datetime | None:
    """Excel nao guarda fuso: vai a hora local, sem tzinfo."""
    stamp = _aware(stamp)
    return stamp.astimezone(TZ).replace(tzinfo=None) if stamp else None


def is_ad_lead(contact: Contact, source: dict) -> bool:
    if source.get("channel") in ("meta_ads", "google_ads"):
        return True
    utm = contact.utm or {}
    medium = str(utm.get("utm_medium") or "").lower()
    src = str(utm.get("utm_source") or "").lower()
    if medium and any(p in medium for p in _PAID_MEDIUMS):
        return True
    if src in _AD_SOURCES and medium not in ("organic", "referral", "email"):
        return True
    return bool(contact.fbc or contact.ttclid)


def _platform_label(contact: Contact, source: dict) -> str:
    if source.get("channel") == "meta_ads":
        return f"{source.get('platform_label') or 'Meta'} · anúncio WhatsApp"
    if source.get("channel") == "google_ads":
        return "Google Ads"
    utm = contact.utm or {}
    src = str(utm.get("utm_source") or "").lower()
    if src in ("ig", "instagram"):
        return "Instagram · link/formulário"
    if src in ("fb", "facebook", "meta"):
        return "Facebook · link/formulário"
    if src in ("google", "googleads", "google_ads", "adwords", "youtube"):
        return "Google · link/formulário"
    if src:
        return f"Link pago · {src}"
    return "Anúncio (link pago)"


def _response_minutes(contact: Contact) -> float | None:
    first = _aware(contact.first_response_at)
    arrived = _aware(contact.whatsapp_arrived_at or contact.created_at)
    if not first or not arrived or first < arrived:
        return None
    return round((first - arrived).total_seconds() / 60, 1)


async def collect(session: AsyncSession, number_ids: list[int], start: date, end: date) -> dict:
    """Os dados do relatorio, sem formatacao (a planilha e os testes usam isto)."""
    lo, hi = _utc_range(start, end)
    numbers = {
        n.id: n
        for n in (await session.execute(select(WaNumber).where(WaNumber.id.in_(number_ids)))).scalars().all()
    }
    contacts = (
        await session.execute(
            select(Contact)
            .where(Contact.wa_number_id.in_(number_ids))
            .where(or_(Contact.created_at.between(lo, hi), Contact.whatsapp_arrived_at.between(lo, hi)))
            .order_by(Contact.created_at)
        )
    ).scalars().all()

    global_cfg = await settings_store.load(session)
    cfgs = {nid: numbers_service.effective_cfg(global_cfg, n) for nid, n in numbers.items()}
    known = await campaigns_service.campaigns_for(session, (c.source_id for c in contacts))

    leads = []
    for c in contacts:
        source = campaigns_service.lead_source(c, known.get(c.source_id or ""), cfgs.get(c.wa_number_id))
        if is_ad_lead(c, source):
            leads.append((c, source))
    ids = [c.id for c, _ in leads]

    conversions: dict[int, list[Conversion]] = {}
    analyses: dict[int, ConversationAnalysis] = {}
    forms: dict[int, list[tuple[FormResponse, LeadForm]]] = {}
    for i in range(0, len(ids), 1000):
        chunk = ids[i : i + 1000]
        for conv in (
            await session.execute(
                select(Conversion).where(Conversion.contact_id.in_(chunk), Conversion.is_test.is_(False))
                .order_by(Conversion.created_at)
            )
        ).scalars():
            conversions.setdefault(conv.contact_id, []).append(conv)
        for an in (
            await session.execute(
                select(ConversationAnalysis).where(ConversationAnalysis.contact_id.in_(chunk))
                .order_by(ConversationAnalysis.id)
            )
        ).scalars():
            analyses[an.contact_id] = an  # a mais recente fica
        for resp, form in (
            await session.execute(
                select(FormResponse, LeadForm).join(LeadForm, LeadForm.id == FormResponse.form_id)
                .where(FormResponse.contact_id.in_(chunk)).order_by(FormResponse.id)
            )
        ).all():
            forms.setdefault(resp.contact_id, []).append((resp, form))

    labels_by_line = {nid: funnel.funnel_config(n.overrides)["labels"] for nid, n in numbers.items()}
    return {
        "start": start,
        "end": end,
        "numbers": numbers,
        "labels": labels_by_line,
        "leads": leads,
        "conversions": conversions,
        "analyses": analyses,
        "forms": forms,
    }


def _form_text(entries: list[tuple[FormResponse, LeadForm]]) -> str:
    parts = []
    for resp, form in entries:
        names = {f.get("id"): f.get("label") for f in (form.fields or []) if isinstance(f, dict)}
        answers = "; ".join(
            f"{names.get(k) or k}: {v}" for k, v in (resp.answers or {}).items() if v not in (None, "")
        )
        qual = {True: " [qualificado]", False: " [não qualificado]"}.get(resp.qualified, "")
        parts.append(f"{form.title}{qual} — {answers}")
    return "\n".join(parts)


def summarize(data: dict) -> dict:
    leads = data["leads"]
    conv = data["conversions"]
    n = len(leads)
    reached = {s: sum(1 for c, _ in leads if getattr(c, funnel.MILESTONE[s], None)) for s in funnel.MILESTONE}
    answered = [m for m in (_response_minutes(c) for c, _ in leads) if m is not None]
    closed = [c for c, _ in leads if c.closed_at]
    quotes = [c.quote_value for c, _ in leads if c.quote_value]
    deals = [c.deal_value for c, _ in leads if c.closed_at and c.deal_value]
    conv_value = sum(v.value or 0 for c, _ in leads for v in conv.get(c.id, []))
    channels: dict[str, int] = {}
    for c, s in leads:
        key = _platform_label(c, s)
        channels[key] = channels.get(key, 0) + 1
    return {
        "leads": n,
        "channels": channels,
        "answered": len(answered),
        "avg_response_min": round(sum(answered) / len(answered), 1) if answered else None,
        "reached": reached,
        "lost": sum(1 for c, _ in leads if c.lost_at),
        "closed": len(closed),
        "close_rate": round(len(closed) / n, 4) if n else None,
        "quotes": len(quotes),
        "quote_total": round(sum(quotes), 2),
        "deal_total": round(sum(deals), 2),
        "avg_ticket": round(sum(deals) / len(deals), 2) if deals else None,
        "conversions": sum(len(conv.get(c.id, [])) for c, _ in leads),
        "conversion_value": round(conv_value, 2),
    }




# --- modelo do relatorio pelo funil ----------------------------------------------

# as etapas que viram numero em destaque, por modelo de funil (as escondidas saem)
FOCUS = {
    "clinica": ("agendado", "compareceu", "fechado"),
    "imobiliaria": ("agendado", "compareceu", "fechado"),
    "leilao": ("agendado", "compareceu", "fechado"),
    "vendas": ("agendado", "fechado"),
    "servicos": ("agendado", "fechado"),
    "educacao": ("agendado", "compareceu", "fechado"),
    "simples": ("conversando", "fechado"),
}
INTRO = {
    "clinica": "Quantos pacientes chegaram pelos anúncios, quantos agendaram, compareceram e fecharam tratamento.",
    "imobiliaria": "Quantos interessados chegaram pelos anúncios, agendaram visita, visitaram e fecharam negócio.",
    "leilao": "Quantos interessados chegaram pelos anúncios, se habilitaram, deram lance e arremataram.",
    "vendas": "Quantos leads chegaram pelos anúncios, receberam proposta e compraram.",
    "servicos": "Quantos clientes chegaram pelos anúncios, receberam orçamento e fecharam o serviço.",
    "educacao": "Quantos alunos chegaram pelos anúncios, agendaram aula, participaram e se matricularam.",
    "simples": "Quantos leads chegaram pelos anúncios, foram atendidos e fecharam.",
}


def report_funnel(data: dict, preset: str | None = None) -> dict:
    """Nomes/etapas do relatorio: o modelo escolhido, ou o funil salvo da linha."""
    if preset in funnel.PRESETS:
        base = funnel.PRESETS[preset]
        return {"preset": preset, "name": base["name"], "labels": dict(base["labels"]), "hidden": list(base["hidden"])}
    numbers = data["numbers"]
    if len(numbers) == 1:
        cfg = funnel.funnel_config(next(iter(numbers.values())).overrides)
        name = funnel.PRESETS.get(cfg["preset"], {}).get("name") or "Funil personalizado"
        return {"preset": cfg["preset"], "name": name, "labels": cfg["labels"], "hidden": cfg["hidden"]}
    base = funnel.PRESETS[funnel.DEFAULT_PRESET]
    return {"preset": funnel.DEFAULT_PRESET, "name": base["name"], "labels": dict(base["labels"]),
            "hidden": list(base["hidden"])}


def _brl(v: float | None) -> str:
    if v is None:
        return "—"
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def _pct(part: int | float, whole: int | float) -> str:
    return f"{(part / whole * 100):.0f}%".replace(".", ",") if whole else "—"


def _dur(minutes: float | None) -> str:
    if minutes is None:
        return "—"
    if minutes < 60:
        return f"{minutes:.0f} min"
    hours = minutes / 60
    return f"{hours:.1f} h".replace(".", ",") if hours < 48 else f"{hours / 24:.1f} dias".replace(".", ",")


def _first_name(name: str | None) -> str:
    return (name or "").strip().split(" ")[0] or "—"


_CSS = """
:root{--ink:#16211c;--ink2:#4a5852;--ink3:#7d8a84;--line:#e3e8e5;--bg:#f5f7f6;--card:#fff;
--brand:#1f7a52;--brand2:#e8f3ee;--bar:#2f8f63;--track:#edf1ef}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
.page{max-width:960px;margin:0 auto;padding:32px 28px 48px}
header{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;border-bottom:3px solid var(--brand);
padding-bottom:16px;margin-bottom:24px}
h1{font-size:26px;margin:0 0 4px;letter-spacing:-.01em}h2{font-size:16px;margin:0 0 12px}
.muted{color:var(--ink2)}.small{font-size:12px;color:var(--ink3)}
.tag{display:inline-block;background:var(--brand2);color:var(--brand);font-weight:600;font-size:12px;
border-radius:999px;padding:3px 10px}
.kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:24px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.kpi .v{font-size:28px;font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums;white-space:nowrap}
.kpi .v.money{font-size:24px}
.kpi .l{font-size:12px;color:var(--ink2)}.kpi .s{font-size:12px;color:var(--ink3);margin-top:2px}
.kpi.hero{background:var(--brand);border-color:var(--brand);color:#fff}.kpi.hero .l,.kpi.hero .s{color:#d9efe4}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin-bottom:16px;
break-inside:avoid}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}.grid2 section{margin-bottom:0}
.row{display:grid;grid-template-columns:170px 1fr 92px;align-items:center;gap:12px;margin:8px 0}
.row .name{font-size:13px}.row .num{text-align:right;font-variant-numeric:tabular-nums;font-size:13px}
.row .num b{font-size:14px}.track{background:var(--track);border-radius:4px;height:14px;overflow:hidden}
.fill{background:var(--bar);height:100%;border-radius:4px;min-width:2px}
.days{display:flex;align-items:flex-end;gap:8px;height:140px;padding-top:8px}
.day{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;gap:4px}
.day .b{width:100%;max-width:44px;background:var(--bar);border-radius:4px 4px 0 0;min-height:2px}
.day .n{font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}.day .d{font-size:11px;color:var(--ink3)}
table{width:100%;border-collapse:collapse;font-size:12.5px}th{text-align:left;font-weight:600;color:var(--ink2);
border-bottom:1px solid var(--line);padding:6px 8px}td{border-bottom:1px solid var(--line);padding:7px 8px;
vertical-align:top}td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}tr:last-child td{border-bottom:0}
ul.ins{margin:0;padding-left:18px}ul.ins li{margin:4px 0}
.stage{display:inline-block;border-radius:6px;padding:1px 7px;background:var(--track);font-size:11.5px}
.stage.won{background:var(--brand2);color:var(--brand);font-weight:600}
.empty{padding:24px;text-align:center;color:var(--ink3)}
.actions{position:fixed;right:20px;bottom:20px}
.actions button{background:var(--brand);color:#fff;border:0;border-radius:10px;padding:10px 16px;font-weight:600;
font-size:14px;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.15)}
footer{margin-top:24px;text-align:center;font-size:11.5px;color:var(--ink3)}
@media (max-width:720px){.kpis{grid-template-columns:1fr 1fr}.grid2{grid-template-columns:1fr}.row{grid-template-columns:110px 1fr 80px}}
@media print{body{background:#fff}.page{padding:0;max-width:none}.actions{display:none}
section,.kpi{border-color:#d5dcd8}@page{size:A4;margin:14mm}}
"""


def _bars(rows: list[tuple[str, float, str]]) -> str:
    """Barras horizontais de uma serie so: (rotulo, valor, texto da direita)."""
    top = max((v for _, v, _ in rows), default=0) or 1
    out = []
    for name, value, right in rows:
        width = max(0.0, value / top * 100)
        out.append(
            f'<div class="row"><div class="name">{html.escape(name)}</div>'
            f'<div class="track"><div class="fill" style="width:{width:.1f}%"></div></div>'
            f'<div class="num">{right}</div></div>'
        )
    return "".join(out)


def build_html(data: dict, preset: str | None = None) -> str:
    fn = report_funnel(data, preset)
    labels = fn["labels"]
    label = lambda stage: labels.get(stage) or funnel.LABELS.get(stage, stage)  # noqa: E731
    visible = [s for s in funnel.ORDER if s == "novo" or s not in fn["hidden"]]
    focus = [s for s in FOCUS.get(fn["preset"], ("agendado", "fechado")) if s not in fn["hidden"]]
    sm = summarize(data)
    leads = data["leads"]
    n = sm["leads"]
    esc = html.escape
    clients = ", ".join(x.label for x in data["numbers"].values()) or "—"
    period = f"{data['start'].strftime('%d/%m/%Y')} a {data['end'].strftime('%d/%m/%Y')}"
    quote_stage = "agendado" if "agendado" in visible and any(
        w in label("agendado").lower() for w in ("orçamento", "orcamento", "proposta")) else None

    # --- numeros em destaque ----------------------------------------------------
    kpis = [f'<div class="kpi hero"><div class="l">Leads vindos de anúncio</div><div class="v">{n}</div>'
            f'<div class="s">{period}</div></div>']
    for stage in focus:
        count = sm["reached"][stage]
        kpis.append(f'<div class="kpi"><div class="l">{esc(label(stage))}</div><div class="v">{count}</div>'
                    f'<div class="s">{_pct(count, n)} dos leads</div></div>')
    kpis.append(f'<div class="kpi"><div class="l">Valor em vendas</div><div class="v money">{_brl(sm["deal_total"])}</div>'
                f'<div class="s">ticket médio {_brl(sm["avg_ticket"])}</div></div>')
    if quote_stage and sm["quotes"]:
        kpis.append(f'<div class="kpi"><div class="l">Valor em {esc(label(quote_stage).lower())}</div>'
                    f'<div class="v money">{_brl(sm["quote_total"])}</div><div class="s">{sm["quotes"]} com valor</div></div>')
    kpis.append(f'<div class="kpi"><div class="l">Tempo médio da 1ª resposta</div>'
                f'<div class="v">{_dur(sm["avg_response_min"])}</div>'
                f'<div class="s">{sm["answered"]} de {n} respondidos</div></div>')

    # --- funil ------------------------------------------------------------------
    funnel_rows = []
    for stage in visible:
        count = n if stage == "novo" else sm["reached"][stage]
        funnel_rows.append((label(stage) if stage != "novo" else "Chegaram", count, f"<b>{count}</b> · {_pct(count, n)}"))
    side = []
    followup = sum(1 for c, _ in leads if c.stage == "followup")
    if followup:
        side.append(f"{followup} em {esc(label('followup').lower())}")
    if sm["lost"]:
        side.append(f"{sm['lost']} {esc(label('perdido').lower())}")

    # --- origem -----------------------------------------------------------------
    origin_rows = [(name, count, f"<b>{count}</b> · {_pct(count, n)}")
                   for name, count in sorted(sm["channels"].items(), key=lambda x: -x[1])]

    # --- campanhas ----------------------------------------------------------------
    groups: dict[str, dict] = {}
    for c, s in leads:
        key = s.get("campaign_name") or (c.utm or {}).get("utm_campaign") or "(sem campanha identificada)"
        g = groups.setdefault(key, {"leads": 0, "focus": 0, "won": 0, "value": 0.0})
        g["leads"] += 1
        mid = focus[0] if focus and focus[0] != "fechado" else None
        if mid and getattr(c, funnel.MILESTONE[mid], None):
            g["focus"] += 1
        if c.closed_at:
            g["won"] += 1
            g["value"] += c.deal_value or 0
    mid_label = label(focus[0]) if focus and focus[0] != "fechado" else None
    camp_rows = "".join(
        f"<tr><td>{esc(name)}</td><td class='r'>{g['leads']}</td>"
        + (f"<td class='r'>{g['focus']}</td>" if mid_label else "")
        + f"<td class='r'>{g['won']}</td><td class='r'>{_brl(g['value']) if g['value'] else '—'}</td></tr>"
        for name, g in sorted(groups.items(), key=lambda x: (-x[1]["won"], -x[1]["leads"]))
    )

    # --- dia a dia --------------------------------------------------------------
    days = []
    day = data["start"]
    while day <= data["end"]:
        count = sum(1 for c, _ in leads if (_local(c.whatsapp_arrived_at or c.created_at) or datetime.min).date() == day)
        days.append((day, count))
        day += timedelta(days=1)
    top_day = max((c for _, c in days), default=0) or 1
    weekdays = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    days_html = "".join(
        f'<div class="day"><div class="n">{c}</div><div class="b" style="height:{c / top_day * 100:.0f}%"></div>'
        f'<div class="d">{weekdays[d.weekday()]} {d.strftime("%d/%m")}</div></div>'
        for d, c in days
    )

    # --- destaques ----------------------------------------------------------------
    insights = []
    if groups:
        best = max(groups.items(), key=lambda x: x[1]["leads"])
        insights.append(f"A campanha que mais trouxe leads foi <b>{esc(best[0])}</b> ({best[1]['leads']}).")
        won = max(groups.items(), key=lambda x: (x[1]["won"], x[1]["value"]))
        if won[1]["won"]:
            insights.append(f"A que mais converteu em {esc(label('fechado').lower())} foi <b>{esc(won[0])}</b> "
                            f"({won[1]['won']}{', ' + _brl(won[1]['value']) if won[1]['value'] else ''}).")
    if days and max(c for _, c in days):
        peak = max(days, key=lambda x: x[1])
        insights.append(f"O dia com mais leads foi <b>{weekdays[peak[0].weekday()]} {peak[0].strftime('%d/%m')}</b> "
                        f"({peak[1]}).")
    if sm["avg_response_min"] is not None:
        insights.append(f"Os leads foram respondidos em <b>{_dur(sm['avg_response_min'])}</b> em média — "
                        "quanto mais rápido, maior a chance de fechar.")
    unanswered = n - sm["answered"]
    if n and unanswered:
        insights.append(f"<b>{unanswered}</b> lead(s) do período ainda sem resposta registrada.")
    if n and sm["closed"]:
        insights.append(f"Taxa de {esc(label('fechado').lower())}: <b>{_pct(sm['closed'], n)}</b> dos leads de anúncio.")

    # --- lista de leads --------------------------------------------------------------
    lead_rows = []
    for c, s in sorted(leads, key=lambda x: _aware(x[0].whatsapp_arrived_at or x[0].created_at)):
        arrived = _local(c.whatsapp_arrived_at or c.created_at)
        stage = c.stage or "novo"
        value = c.deal_value if c.closed_at else (c.quote_value if c.quote_value else None)
        lead_rows.append(
            f"<tr><td>{arrived.strftime('%d/%m %H:%M') if arrived else '—'}</td>"
            f"<td>{esc(_first_name(c.name))}</td>"
            f"<td>{esc(_platform_label(c, s))}</td>"
            f"<td>{esc(s.get('campaign_name') or (c.utm or {}).get('utm_campaign') or '—')}</td>"
            f"<td><span class='stage{' won' if stage == 'fechado' else ''}'>{esc(label(stage))}</span></td>"
            f"<td class='r'>{_brl(value) if value else '—'}</td></tr>"
        )

    generated = datetime.now(TZ).strftime("%d/%m/%Y às %H:%M")
    intro = INTRO.get(fn["preset"], "Os leads que chegaram pelos anúncios e o que aconteceu com cada um.")
    empty = '<div class="empty">Nenhum lead de anúncio neste período.</div>'
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Relatório comercial — {esc(clients)} — {period}</title><style>{_CSS}</style></head>
<body><div class="page">
<header><div><div class="small">Relatório comercial · leads de anúncio</div><h1>{esc(clients)}</h1>
<div class="muted">{period}</div></div><div><span class="tag">{esc(fn["name"])}</span></div></header>
<p class="muted" style="margin:-8px 0 20px">{esc(intro)}</p>
<div class="kpis">{''.join(kpis)}</div>
<div class="grid2">
<section><h2>Funil do período</h2>{_bars(funnel_rows) if n else empty}
{f'<p class="small" style="margin:10px 0 0">Além disso: {", ".join(side)}.</p>' if side else ''}</section>
<section><h2>De onde vieram</h2>{_bars(origin_rows) if n else empty}</section>
</div>
<section style="margin-top:16px"><h2>Leads por dia</h2>{f'<div class="days">{days_html}</div>' if n else empty}</section>
<section><h2>Campanhas</h2>{f'''<table><thead><tr><th>Campanha</th><th class="r">Leads</th>
{f'<th class="r">{esc(mid_label)}</th>' if mid_label else ''}<th class="r">{esc(label("fechado"))}</th>
<th class="r">Valor</th></tr></thead><tbody>{camp_rows}</tbody></table>''' if groups else empty}</section>
{f'<section><h2>Destaques da semana</h2><ul class="ins">{"".join(f"<li>{i}</li>" for i in insights)}</ul></section>' if insights else ''}
<section><h2>Leads do período</h2>{f'''<table><thead><tr><th>Chegou</th><th>Nome</th><th>Origem</th><th>Campanha</th>
<th>Etapa</th><th class="r">Valor</th></tr></thead><tbody>{"".join(lead_rows)}</tbody></table>''' if lead_rows else empty}</section>
<footer>Gerado em {generated} · somente leads vindos de anúncios (Meta e Google)</footer>
</div>
<div class="actions"><button onclick="window.print()">Salvar em PDF / imprimir</button></div>
</body></html>"""
