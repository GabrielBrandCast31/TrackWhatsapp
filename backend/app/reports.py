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




# --- visual ------------------------------------------------------------------------
# Cores de dado: slots 1 e 2 da paleta categorica validada (azul = leads, laranja =
# fechamentos); verde e a cor da marca so nos destaques de texto. Um modo so (claro):
# e documento pro cliente, feito pra imprimir.

_CSS = """
:root{--ink:#191919;--ink2:#555e5a;--ink3:#7c8580;--line:#e4e8e6;--bg:#f4f6f5;--card:#fff;
--brand:#1f7a52;--brand2:#e7f3ed;--s1:#257de0;--s1soft:#e6f0fc;--s2:#f47230;--s2soft:#fdebe2;--track:#eef1f0}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
.page{max-width:1040px;margin:0 auto;padding:32px 28px 56px}
header{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;padding-bottom:18px;margin-bottom:8px}
h1{font-size:28px;margin:0;letter-spacing:-.02em}h2{font-size:15px;margin:0}
.eyebrow{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--brand)}
.muted{color:var(--ink2)}.small{font-size:12px;color:var(--ink3)}
.tag{display:inline-block;background:var(--brand2);color:var(--brand);font-weight:600;font-size:12px;border-radius:999px;
padding:4px 12px}
.lead{margin:0 0 22px;color:var(--ink2);max-width:760px}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;position:relative;
overflow:hidden}
.kpi .l{font-size:12.5px;color:var(--ink2)}.kpi .v{font-size:30px;font-weight:700;letter-spacing:-.02em;
font-variant-numeric:tabular-nums;white-space:nowrap;margin-top:2px}.kpi .v.money{font-size:24px;margin-top:6px}
.kpi .s{font-size:12px;color:var(--ink3);margin-top:2px}
.kpi.hero{background:linear-gradient(135deg,#1f7a52,#2c9a69);border:0;color:#fff}.kpi.hero .l,.kpi.hero .s{color:#d8f0e4}
.spark{display:flex;align-items:flex-end;gap:3px;height:34px;margin-top:10px}
.spark i{flex:1;background:rgba(255,255,255,.55);border-radius:3px 3px 0 0;min-height:2px}
.meter{height:6px;background:var(--track);border-radius:4px;margin-top:10px;overflow:hidden}
.meter b{display:block;height:100%;background:var(--s1);border-radius:4px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 20px;margin-bottom:16px;
break-inside:avoid}
.card-h{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px;flex-wrap:wrap}
.grid2{display:grid;grid-template-columns:1.25fr 1fr;gap:16px}.grid2 .card{margin-bottom:16px}
/* funil em degraus */
.fstep{display:grid;grid-template-columns:150px 1fr 70px;align-items:center;gap:12px}
.fbar{height:30px;display:flex;justify-content:center}
.fbar b{display:block;height:100%;background:var(--s1);border-radius:6px;min-width:4px;transition:filter .15s}
.fbar b:hover{filter:brightness(1.12)}
.fstep .n{text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
.fname{font-size:13px}.fpass{grid-column:2;text-align:center;font-size:11.5px;color:var(--ink3);margin:2px 0}
.fpass em{font-style:normal;color:var(--ink2);font-weight:600}
/* barras horizontais */
.hrow{display:grid;grid-template-columns:minmax(0,1fr) 72px 64px 54px;align-items:center;gap:10px;margin:9px 0}
.hhead{margin:0 0 -2px}
.hrow .name{font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.htrack{height:10px;background:var(--track);border-radius:4px;overflow:hidden}
.htrack b{display:block;height:100%;background:var(--s1);border-radius:4px;min-width:2px}
.hrow .num{text-align:right;font-variant-numeric:tabular-nums;font-size:13px}
/* colunas por dia */
.legend{display:flex;gap:14px;font-size:12px;color:var(--ink2)}
.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}
.cols{display:flex;align-items:stretch;gap:10px;height:190px;border-bottom:1px solid var(--line);padding-top:16px}
.col{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;position:relative;cursor:default}
.col .pair{display:flex;align-items:flex-end;gap:2px;height:100%;width:100%;justify-content:center}
.col .pair b{width:42%;max-width:26px;border-radius:4px 4px 0 0;min-height:2px}
.col .pair b.a{background:var(--s1)}.col .pair b.c{background:var(--s2)}
.col:hover .pair b{filter:brightness(1.1)}.col .top{font-size:11.5px;font-weight:600;margin-bottom:3px;
font-variant-numeric:tabular-nums}
.xlab{display:flex;gap:10px;margin-top:6px}.xlab div{flex:1;text-align:center;font-size:11px;color:var(--ink3)}
/* ranking */
.tabs{display:flex;gap:4px;background:var(--track);padding:3px;border-radius:10px}
.tabs button,.sort button{border:0;background:transparent;font:inherit;font-size:12.5px;padding:6px 12px;border-radius:8px;
cursor:pointer;color:var(--ink2)}
.tabs button.on{background:#fff;color:var(--ink);font-weight:600;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.sort{display:flex;gap:2px;align-items:center;font-size:12px;color:var(--ink3)}
.sort button.on{color:var(--brand);font-weight:700;text-decoration:underline;text-underline-offset:3px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;font-weight:600;color:var(--ink2);font-size:12px;border-bottom:1px solid var(--line);padding:7px 8px}
td{border-bottom:1px solid var(--line);padding:9px 8px;vertical-align:middle}
td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}tr:last-child td{border-bottom:0}
.rank{display:inline-grid;place-items:center;width:22px;height:22px;border-radius:7px;background:var(--track);
font-size:11.5px;font-weight:700;color:var(--ink2);margin-right:8px}
tr.best .rank{background:var(--brand);color:#fff}
.nm{font-weight:600}.sub{font-size:11.5px;color:var(--ink3)}
.cell-bar{display:flex;align-items:center;gap:8px;justify-content:flex-end}
.cell-bar i{display:block;height:8px;border-radius:3px;background:var(--s1)}.cell-bar i.c{background:var(--s2)}
.rate{display:inline-block;min-width:46px;text-align:center;border-radius:6px;padding:2px 6px;font-weight:700;font-size:12px;
background:var(--s2soft);color:#a8461a}
.rate.zero{background:var(--track);color:var(--ink3);font-weight:500}
.panel{display:none}.panel.on{display:block}
.ptitle{display:none}
ul.ins{margin:0;padding:0;list-style:none;display:grid;grid-template-columns:1fr 1fr;gap:10px}
ul.ins li{background:var(--bg);border-radius:12px;padding:12px 14px;font-size:13px}
ul.ins li b{color:var(--ink)}
.stage{display:inline-block;border-radius:6px;padding:2px 8px;background:var(--track);font-size:11.5px}
.stage.won{background:var(--brand2);color:var(--brand);font-weight:600}
.empty{padding:28px;text-align:center;color:var(--ink3)}
#tip{position:fixed;pointer-events:none;background:#191919;color:#fff;font-size:12px;line-height:1.45;padding:8px 10px;
border-radius:8px;box-shadow:0 6px 18px rgba(0,0,0,.18);opacity:0;transition:opacity .08s;z-index:50;max-width:260px}
#tip b{font-weight:700}
.actions{position:fixed;right:20px;bottom:20px}
.actions button{background:var(--brand);color:#fff;border:0;border-radius:12px;padding:11px 18px;font-weight:600;font-size:14px;
cursor:pointer;box-shadow:0 6px 18px rgba(0,0,0,.18)}
footer{margin-top:28px;text-align:center;font-size:11.5px;color:var(--ink3)}
@media (max-width:820px){.kpis{grid-template-columns:1fr 1fr!important}.grid2{grid-template-columns:1fr}ul.ins{grid-template-columns:1fr}
.fstep{grid-template-columns:100px 1fr 50px}}
@media print{body{background:#fff}.page{padding:0;max-width:none}.actions,#tip,.tabs,.sort{display:none}
.panel{display:block!important;margin-bottom:18px}.ptitle{display:block;font-weight:600;margin:4px 0 6px}
.card,.kpi{border-color:#d7ddda}.kpi.hero{-webkit-print-color-adjust:exact;print-color-adjust:exact}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact}@page{size:A4;margin:10mm}
body{font-size:11.5px}.kpis{grid-template-columns:repeat(3,1fr)!important;gap:8px}.kpi{padding:10px 12px}
.kpi .v{font-size:22px}.kpi .v.money{font-size:18px}.grid2{grid-template-columns:1.25fr 1fr;gap:10px}
.card{padding:12px 14px;margin-bottom:10px}.card.flow{break-inside:auto}.fbar{height:20px}
table{font-size:10.5px}td{padding:4px 6px}th{padding:4px 6px}.sub{font-size:9.5px}
td,th{white-space:nowrap}td .nm,td .sub{white-space:normal}.cols{height:140px}h1{font-size:22px}
.hrow{grid-template-columns:minmax(0,1fr) 50px 52px 44px}.fstep{grid-template-columns:110px 1fr 40px}
.lead{margin-bottom:12px}tr{break-inside:avoid}.card-h,.ptitle,thead{break-after:avoid}.card.flow{break-before:auto}}
"""

_JS = """
(function(){
var tip=document.getElementById('tip');
document.addEventListener('mousemove',function(e){
  var t=e.target.closest('[data-tip]');
  if(!t){tip.style.opacity=0;return}
  tip.innerHTML=t.getAttribute('data-tip');tip.style.opacity=1;
  var x=e.clientX+14,y=e.clientY+14,w=tip.offsetWidth,h=tip.offsetHeight;
  if(x+w>innerWidth-8)x=e.clientX-w-14;if(y+h>innerHeight-8)y=e.clientY-h-14;
  tip.style.left=x+'px';tip.style.top=y+'px';
});
document.querySelectorAll('.tabs button').forEach(function(b){b.addEventListener('click',function(){
  document.querySelectorAll('.tabs button').forEach(function(x){x.classList.toggle('on',x===b)});
  document.querySelectorAll('.panel').forEach(function(p){p.classList.toggle('on',p.id===b.dataset.panel)});
})});
document.querySelectorAll('.sort button').forEach(function(b){b.addEventListener('click',function(){
  document.querySelectorAll('.sort button').forEach(function(x){x.classList.toggle('on',x===b)});
  var key=b.dataset.key;
  document.querySelectorAll('.panel tbody').forEach(function(tb){
    var rows=[].slice.call(tb.rows);
    rows.sort(function(a,c){return (+a.dataset.unknown-+c.dataset.unknown)||(+c.dataset[key]-+a.dataset[key])||(+c.dataset.won-+a.dataset.won)||(+c.dataset.leads-+a.dataset.leads)});
    rows.forEach(function(r,i){tb.appendChild(r);r.classList.toggle('best',i===0);r.querySelector('.rank').textContent=i+1});
  });
})});
})();
"""


def _spark(values: list[int]) -> str:
    top = max(values, default=0) or 1
    return '<div class="spark">' + "".join(f'<i style="height:{v / top * 100:.0f}%"></i>' for v in values) + "</div>"


def _hbars(rows: list[tuple[str, int, int]], total: int) -> str:
    """Barras horizontais de uma serie (leads por origem): (rotulo, valor, fechados)."""
    top = max((v for _, v, _ in rows), default=0) or 1
    out = []
    for name, value, won in rows:
        tip = f"<b>{html.escape(name)}</b><br>{value} lead(s) · {_pct(value, total)}<br>{won} fechado(s)"
        out.append(
            f'<div class="hrow" data-tip="{html.escape(tip)}"><div class="name">{html.escape(name)}</div>'
            f'<div class="htrack"><b style="width:{value / top * 100:.1f}%"></b></div>'
            f'<div class="num"><b>{value}</b> <span class="small">{_pct(value, total)}</span></div>'
            f'<div class="num"><span class="{"rate" if won else "rate zero"}">{_pct(won, value)}</span></div></div>'
        )
    head = ('<div class="hrow hhead"><div></div><div></div><div class="num small">leads</div>'
            '<div class="num small">fecham.</div></div>')
    return head + "".join(out)


def _rank_level(leads: list, level: str, focus_stage: str | None) -> list[dict]:
    """Campanha / conjunto / anuncio: leads, etapa do meio, fechados, taxa e valor."""
    groups: dict[str, dict] = {}
    for c, s in leads:
        utm = c.utm or {}
        campaign = s.get("campaign_name") or utm.get("utm_campaign") or "(sem campanha identificada)"
        if level == "campaign":
            key, sub = campaign, _platform_label(c, s)
        elif level == "adset":
            key = s.get("adset_name") or utm.get("utm_term") or "(sem conjunto identificado)"
            sub = campaign
        else:
            key = s.get("ad_name") or utm.get("utm_content") or s.get("ad_id") or "(sem anúncio identificado)"
            sub = " · ".join(x for x in (c.ad_headline, s.get("adset_name") or utm.get("utm_term")) if x) or campaign
        g = groups.setdefault(key, {"name": key, "sub": sub, "leads": 0, "focus": 0, "won": 0, "value": 0.0})
        g["leads"] += 1
        if focus_stage and getattr(c, funnel.MILESTONE[focus_stage], None):
            g["focus"] += 1
        if c.closed_at:
            g["won"] += 1
            g["value"] += c.deal_value or 0
    out = list(groups.values())
    for g in out:
        g["rate"] = g["won"] / g["leads"] if g["leads"] else 0
        g["frate"] = g["focus"] / g["leads"] if g["leads"] else 0
    # o que nao foi identificado vai pro fim: o ranking e sobre campanhas/anuncios de verdade
    out.sort(key=lambda g: (g["name"].startswith("(sem"), -g["won"], -g["focus"], -g["leads"]))
    return out


def _rank_table(rows: list[dict], focus_label: str | None, won_label: str) -> str:
    if not rows:
        return '<div class="empty">Sem dados neste período.</div>'
    esc = html.escape
    top_leads = max(r["leads"] for r in rows) or 1
    top_won = max(r["won"] for r in rows) or 1
    body = []
    for i, r in enumerate(rows[:15]):
        rate_cls = "rate" if r["won"] else "rate zero"
        tip = (f"<b>{esc(r['name'])}</b><br>{r['leads']} lead(s)"
               + (f" · {r['focus']} em {esc(focus_label.lower())} ({_pct(r['focus'], r['leads'])})" if focus_label else "")
               + f"<br>{r['won']} {esc(won_label.lower())} · taxa {_pct(r['won'], r['leads'])}"
               + (f"<br>{_brl(r['value'])}" if r["value"] else ""))
        body.append(
            f'<tr class="{"best" if i == 0 and not r["name"].startswith("(sem") else ""}" data-tip="{esc(tip)}" data-leads="{r["leads"]}" data-won="{r["won"]}" '
            f'data-rate="{r["rate"]:.4f}" data-value="{r["value"]:.2f}" data-focus="{r["focus"]}" '
            f'data-unknown="{1 if r["name"].startswith("(sem") else 0}">'
            f'<td><span class="rank">{i + 1}</span><span class="nm">{esc(r["name"])}</span>'
            f'<div class="sub" style="margin-left:30px">{esc(r["sub"])}</div></td>'
            f'<td class="r"><div class="cell-bar">{r["leads"]}<i style="width:{r["leads"] / top_leads * 60:.0f}px"></i></div></td>'
            + (f'<td class="r">{r["focus"]} <span class="small">{_pct(r["focus"], r["leads"])}</span></td>' if focus_label else "")
            + f'<td class="r"><div class="cell-bar">{r["won"]}<i class="c" style="width:{r["won"] / top_won * 60:.0f}px"></i></div></td>'
            f'<td class="r"><span class="{rate_cls}">{_pct(r["won"], r["leads"])}</span></td>'
            f'<td class="r">{_brl(r["value"]) if r["value"] else "—"}</td></tr>'
        )
    head = ('<tr><th>Nome</th><th class="r">Leads</th>'
            + (f'<th class="r">{esc(focus_label)}</th>' if focus_label else "")
            + f'<th class="r">{esc(won_label)}</th><th class="r">Taxa</th><th class="r">Valor</th></tr>')
    more = f'<p class="small" style="margin:8px 0 0">+ {len(rows) - 15} com menos resultado.</p>' if len(rows) > 15 else ""
    return f"<table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>{more}"


def build_html(data: dict, preset: str | None = None) -> str:
    fn = report_funnel(data, preset)
    labels = fn["labels"]
    label = lambda stage: labels.get(stage) or funnel.LABELS.get(stage, stage)  # noqa: E731
    visible = [s for s in funnel.ORDER if s == "novo" or s not in fn["hidden"]]
    focus = [s for s in FOCUS.get(fn["preset"], ("agendado", "fechado")) if s not in fn["hidden"]]
    mid = next((s for s in focus if s != "fechado"), None)
    sm = summarize(data)
    leads = data["leads"]
    n = sm["leads"]
    esc = html.escape
    clients = ", ".join(x.label for x in data["numbers"].values()) or "—"
    period = f"{data['start'].strftime('%d/%m/%Y')} a {data['end'].strftime('%d/%m/%Y')}"
    weekdays = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    won_label = label("fechado")
    quote_stage = "agendado" if "agendado" in visible and any(
        w in label("agendado").lower() for w in ("orçamento", "orcamento", "proposta")) else None

    # --- dia a dia ------------------------------------------------------------
    def local_day(stamp):
        loc = _local(stamp)
        return loc.date() if loc else None

    days = []
    day = data["start"]
    while day <= data["end"]:
        a = sum(1 for c, _ in leads if local_day(c.whatsapp_arrived_at or c.created_at) == day)
        w = [c for c, _ in leads if local_day(c.closed_at) == day]
        days.append((day, a, len(w), sum(c.deal_value or 0 for c in w)))
        day += timedelta(days=1)

    # --- KPIs -----------------------------------------------------------------
    kpis = [f'<div class="kpi hero"><div class="l">Leads vindos de anúncio</div><div class="v">{n}</div>'
            f'<div class="s">{period}</div>{_spark([d[1] for d in days])}</div>']
    for stage in focus:
        count = sm["reached"][stage]
        kpis.append(f'<div class="kpi"><div class="l">{esc(label(stage))}</div><div class="v">{count}</div>'
                    f'<div class="s">{_pct(count, n)} dos leads</div>'
                    f'<div class="meter"><b style="width:{(count / n * 100) if n else 0:.0f}%"></b></div></div>')
    kpis.append(f'<div class="kpi"><div class="l">Valor em vendas</div><div class="v money">{_brl(sm["deal_total"])}</div>'
                f'<div class="s">ticket médio {_brl(sm["avg_ticket"])}</div></div>')
    if quote_stage and sm["quotes"]:
        kpis.append(f'<div class="kpi"><div class="l">Valor em {esc(label(quote_stage).lower())}</div>'
                    f'<div class="v money">{_brl(sm["quote_total"])}</div><div class="s">{sm["quotes"]} com valor</div></div>')
    kpis.append(f'<div class="kpi"><div class="l">Tempo médio da 1ª resposta</div>'
                f'<div class="v">{_dur(sm["avg_response_min"])}</div>'
                f'<div class="s">{sm["answered"]} de {n} respondidos</div>'
                f'<div class="meter"><b style="width:{(sm["answered"] / n * 100) if n else 0:.0f}%"></b></div></div>')

    # --- funil em degraus --------------------------------------------------------
    steps = [(("Chegaram" if s == "novo" else label(s)), n if s == "novo" else sm["reached"][s]) for s in visible]
    fun = []
    prev = None
    for name, count in steps:
        if prev is not None:
            fun.append(f'<div class="fstep"><div></div><div class="fpass">↓ <em>{_pct(count, prev)}</em> passaram</div>'
                       f'<div></div></div>')
        width = (count / n * 100) if n else 0
        tip = f"<b>{esc(name)}</b><br>{count} lead(s) · {_pct(count, n)} do total"
        fun.append(f'<div class="fstep" data-tip="{esc(tip)}"><div class="fname">{esc(name)}</div>'
                   f'<div class="fbar"><b style="width:{max(width, 1.5):.1f}%"></b></div><div class="n">{count}</div></div>')
        prev = count
    side = []
    followup = sum(1 for c, _ in leads if c.stage == "followup")
    if followup:
        side.append(f"{followup} em {esc(label('followup').lower())}")
    if sm["lost"]:
        side.append(f"{sm['lost']} {esc(label('perdido').lower())}")

    # --- origem -------------------------------------------------------------------
    by_origin: dict[str, list[int]] = {}
    for c, s in leads:
        slot = by_origin.setdefault(_platform_label(c, s), [0, 0])
        slot[0] += 1
        slot[1] += bool(c.closed_at)
    origin_rows = [(k, v[0], v[1]) for k, v in sorted(by_origin.items(), key=lambda x: -x[1][0])]

    # --- colunas por dia ------------------------------------------------------------
    top = max((max(a, w) for _, a, w, _ in days), default=0) or 1
    col_parts = []
    for d, a, w, v in days:
        tip = f"<b>{weekdays[d.weekday()]} {d.strftime('%d/%m')}</b><br>{a} lead(s)<br>{w} {esc(won_label.lower())}"
        if v:
            tip += f"<br>{_brl(v)}"
        col_parts.append(
            f'<div class="col" data-tip="{esc(tip)}"><div class="top">{a or ""}</div><div class="pair">'
            f'<b class="a" style="height:{a / top * 100:.0f}%"></b><b class="c" style="height:{w / top * 100:.0f}%"></b>'
            f"</div></div>"
        )
    cols = "".join(col_parts)
    xlab = "".join(f"<div>{weekdays[d.weekday()]}<br>{d.strftime('%d/%m')}</div>" for d, *_ in days)

    # --- o que mais converte -----------------------------------------------------------
    levels = [("campaign", "Campanhas"), ("adset", "Conjuntos"), ("ad", "Anúncios")]
    ranks = {lv: _rank_level(leads, lv, mid) for lv, _ in levels}
    mid_label = label(mid) if mid else None
    tabs = "".join(f'<button class="{"on" if i == 0 else ""}" data-panel="p-{lv}">{name}</button>'
                   for i, (lv, name) in enumerate(levels))
    panels = "".join(
        f'<div class="panel{" on" if i == 0 else ""}" id="p-{lv}"><div class="ptitle">{name}</div>'
        f'{_rank_table(ranks[lv], mid_label, won_label)}</div>'
        for i, (lv, name) in enumerate(levels)
    )
    sort = ('<div class="sort">ordenar por <button class="on" data-key="won">' + esc(won_label.lower()) + "</button>"
            + (f'<button data-key="focus">{esc(mid_label.lower())}</button>' if mid_label else "")
            + '<button data-key="rate">taxa</button><button data-key="leads">leads</button>'
            '<button data-key="value">valor</button></div>')

    # --- destaques --------------------------------------------------------------------
    insights = []
    for lv, name in levels:
        rows = ranks[lv]
        best = next((r for r in rows if r["won"]), None) or next((r for r in rows if r["focus"]), None)
        if best and not best["name"].startswith("(sem"):
            what = (f"{best['won']} {esc(won_label.lower())}" if best["won"]
                    else f"{best['focus']} em {esc(mid_label.lower())}" if mid_label else f"{best['leads']} leads")
            singular = {"campaign": "Campanha", "adset": "Conjunto", "ad": "Anúncio"}[lv]
            insights.append(f"<b>{singular} que mais converteu:</b> {esc(best['name'])} — {what} "
                            f"de {best['leads']} lead(s) ({_pct(best['won'] or best['focus'], best['leads'])}).")
    if days and max(d[1] for d in days):
        peak = max(days, key=lambda x: x[1])
        insights.append(f"<b>Dia com mais leads:</b> {weekdays[peak[0].weekday()]} {peak[0].strftime('%d/%m')} "
                        f"({peak[1]}).")
    if sm["avg_response_min"] is not None:
        insights.append(f"<b>Resposta em {_dur(sm['avg_response_min'])}</b> em média — "
                        "quanto mais rápido, maior a chance de fechar.")
    if n and sm["closed"]:
        insights.append(f"<b>Taxa de {esc(won_label.lower())}:</b> {_pct(sm['closed'], n)} dos leads de anúncio"
                        + (f", ticket médio de {_brl(sm['avg_ticket'])}." if sm["avg_ticket"] else "."))
    unanswered = n - sm["answered"]
    if n and unanswered:
        insights.append(f"<b>{unanswered} lead(s)</b> do período ainda sem resposta registrada.")

    # --- lista de leads -------------------------------------------------------------------
    lead_rows = []
    for c, s in sorted(leads, key=lambda x: _aware(x[0].whatsapp_arrived_at or x[0].created_at)):
        arrived = _local(c.whatsapp_arrived_at or c.created_at)
        stage = c.stage or "novo"
        value = c.deal_value if c.closed_at else (c.quote_value if c.quote_value else None)
        utm = c.utm or {}
        lead_rows.append(
            f"<tr><td>{arrived.strftime('%d/%m %H:%M') if arrived else '—'}</td>"
            f"<td>{esc(_first_name(c.name))}</td>"
            f"<td>{esc(_platform_label(c, s))}</td>"
            f"<td>{esc(s.get('campaign_name') or utm.get('utm_campaign') or '—')}"
            f"<div class='sub'>{esc(s.get('ad_name') or utm.get('utm_content') or '')}</div></td>"
            f"<td><span class='stage{' won' if stage == 'fechado' else ''}'>{esc(label(stage))}</span></td>"
            f"<td class='r'>{_brl(value) if value else '—'}</td></tr>"
        )

    generated = datetime.now(TZ).strftime("%d/%m/%Y às %H:%M")
    intro = INTRO.get(fn["preset"], "Os leads que chegaram pelos anúncios e o que aconteceu com cada um.")
    empty = '<div class="empty">Nenhum lead de anúncio neste período.</div>'
    legend = (f'<div class="legend"><span><i style="background:var(--s1)"></i>Leads</span>'
              f'<span><i style="background:var(--s2)"></i>{esc(won_label)}</span></div>')
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Relatório comercial — {esc(clients)} — {period}</title><style>{_CSS}</style></head>
<body><div class="page">
<header><div><div class="eyebrow">Relatório comercial · leads de anúncio</div><h1>{esc(clients)}</h1>
<div class="muted">{period}</div></div><span class="tag">{esc(fn["name"])}</span></header>
<p class="lead">{esc(intro)}</p>
<div class="kpis" style="grid-template-columns:repeat({len(kpis) if len(kpis) <= 5 else (3 if len(kpis) == 6 else 4)},1fr)">{''.join(kpis)}</div>
<div class="grid2">
<div class="card"><div class="card-h"><h2>Funil do período</h2><span class="small">quantos chegaram em cada etapa</span></div>
{''.join(fun) if n else empty}
{f'<p class="small" style="margin:12px 0 0">Além disso: {", ".join(side)}.</p>' if side else ''}</div>
<div class="card"><div class="card-h"><h2>De onde vieram</h2><span class="small">leads e taxa de fechamento por origem</span></div>
{_hbars(origin_rows, n) if n else empty}</div>
</div>
<div class="card"><div class="card-h"><h2>Leads e {esc(won_label.lower())} por dia</h2>{legend}</div>
{f'<div class="cols">{cols}</div><div class="xlab">{xlab}</div>' if n else empty}</div>
<div class="card flow"><div class="card-h"><h2>O que mais converte</h2><div class="tabs">{tabs}</div></div>
<div class="card-h" style="margin-top:-4px">{sort}<span class="small">taxa = {esc(won_label.lower())} ÷ leads</span></div>
{panels if n else empty}</div>
{f'<div class="card"><div class="card-h"><h2>Destaques da semana</h2></div><ul class="ins">{"".join(f"<li>{i}</li>" for i in insights)}</ul></div>' if insights else ''}
<div class="card flow"><div class="card-h"><h2>Leads do período</h2><span class="small">{n} lead(s)</span></div>
{f'''<table><thead><tr><th>Chegou</th><th>Nome</th><th>Origem</th><th>Campanha / anúncio</th>
<th>Etapa</th><th class="r">Valor</th></tr></thead><tbody>{"".join(lead_rows)}</tbody></table>''' if lead_rows else empty}</div>
<footer>Gerado em {generated} · somente leads vindos de anúncios (Meta e Google)</footer>
</div>
<div id="tip"></div>
<div class="actions"><button onclick="window.print()">Salvar em PDF / imprimir</button></div>
<script>{_JS}</script>
</body></html>"""
