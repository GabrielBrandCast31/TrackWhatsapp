"""Relatorio comercial semanal: so os leads de anuncio, com tudo que o sistema sabe deles.

Sai como planilha Excel (.xlsx) com quatro abas:

* Resumo       — numeros do periodo: leads, resposta, funil, orcamentos, vendas, valor;
* Campanhas    — o mesmo por campanha / conjunto / anuncio;
* Leads        — uma linha por lead, com origem, etapa, valores, conversoes, IA e formulario;
* Por dia      — leads e fechamentos dia a dia.

"Lead de anuncio" = o que o CRM ja classifica como Meta Ads (Click to WhatsApp) ou
Google Ads, mais quem chegou por link pago (UTM de Meta/Google ou medium pago,
como os formularios das campanhas de cadastro).
"""

from __future__ import annotations

import io
from datetime import date, datetime, time, timedelta, timezone

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import campaigns as campaigns_service
from app import funnel, numbers as numbers_service, settings_store
from app.attendance import TZ
from app.models import Contact, ConversationAnalysis, Conversion, FormResponse, LeadForm, WaNumber

_PAID_MEDIUMS = ("cpc", "ppc", "paid", "ads", "cpm", "display")
_AD_SOURCES = {"facebook", "fb", "instagram", "ig", "meta", "google", "googleads", "google_ads", "adwords",
               "youtube", "tiktok"}

BRL_FORMAT = '"R$" #,##0.00'
HEADER_FILL = PatternFill("solid", fgColor="1F6F4A")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14)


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


def _no_formulas(wb) -> None:
    """O relatorio nao tem formula nenhuma: texto que comeca com "=" (nome do lead,
    mensagem, resposta de formulario, UTM) vira texto puro, nunca formula do Excel."""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"


def _style_header(ws, row: int, ncols: int) -> None:
    for col in range(1, ncols + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)


def _autosize(ws, widths: dict[int, int] | None = None, max_width: int = 60) -> None:
    for col_cells in ws.columns:
        col = col_cells[0].column
        if widths and col in widths:
            ws.column_dimensions[get_column_letter(col)].width = widths[col]
            continue
        longest = max((len(str(c.value)) for c in col_cells if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(col)].width = min(max(10, longest + 2), max_width)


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


def build_xlsx(data: dict) -> bytes:
    wb = Workbook()
    summary = summarize(data)
    numbers = data["numbers"]
    single = next(iter(data["labels"].values())) if len(data["labels"]) == 1 else funnel.LABELS
    label = lambda stage: single.get(stage, funnel.LABELS.get(stage, stage))  # noqa: E731
    period = f"{data['start'].strftime('%d/%m/%Y')} a {data['end'].strftime('%d/%m/%Y')}"

    # --- Resumo ---------------------------------------------------------------
    ws = wb.active
    ws.title = "Resumo"
    ws["A1"] = "Relatório comercial — leads de anúncio"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"Cliente(s): {', '.join(n.label for n in numbers.values())}"
    ws["A3"] = f"Período: {period}"
    rows: list[tuple[str, object, str | None]] = [
        ("Leads de anúncio", summary["leads"], None),
    ]
    for name, count in sorted(summary["channels"].items(), key=lambda x: -x[1]):
        rows.append((f"   {name}", count, None))
    rows += [
        ("Leads respondidos", summary["answered"], None),
        ("Tempo médio da 1ª resposta (min)", summary["avg_response_min"], None),
    ]
    for stage in ("mql", "conversando", "agendado", "compareceu", "fechado"):
        rows.append((f"Chegaram em “{label(stage)}”", summary["reached"][stage], None))
    rows += [
        (f"{label('perdido')}", summary["lost"], None),
        ("Taxa lead → fechamento", summary["close_rate"], "pct"),
        ("Orçamentos/propostas com valor", summary["quotes"], None),
        ("Valor em orçamentos/propostas", summary["quote_total"], "brl"),
        ("Valor fechado", summary["deal_total"], "brl"),
        ("Ticket médio", summary["avg_ticket"], "brl"),
        ("Conversões enviadas ao Meta/Google", summary["conversions"], None),
        ("Valor das conversões enviadas", summary["conversion_value"], "brl"),
    ]
    ws.append([])
    ws.append(["Indicador", "Valor"])
    _style_header(ws, ws.max_row, 2)
    for name, value, fmt in rows:
        ws.append([name, value if value is not None else "—"])
        cell = ws.cell(row=ws.max_row, column=2)
        if fmt == "brl" and isinstance(value, (int, float)):
            cell.number_format = BRL_FORMAT
        elif fmt == "pct" and isinstance(value, (int, float)):
            cell.number_format = "0.0%"
    _autosize(ws, {1: 44, 2: 20})

    # --- Campanhas ------------------------------------------------------------
    wc = wb.create_sheet("Campanhas")
    head = ["Origem", "Campanha", "Conjunto", "Anúncio", "Leads", label("mql"), label("agendado"),
            label("fechado"), "Valor orçamentos", "Valor fechado", "Valor conversões"]
    wc.append(head)
    _style_header(wc, 1, len(head))
    groups: dict[tuple, dict] = {}
    for c, s in data["leads"]:
        key = (_platform_label(c, s), s.get("campaign_name") or "(sem campanha)", s.get("adset_name") or "",
               s.get("ad_name") or s.get("ad_id") or "")
        g = groups.setdefault(key, {"leads": 0, "mql": 0, "agendado": 0, "fechado": 0, "quote": 0.0,
                                    "deal": 0.0, "conv": 0.0})
        g["leads"] += 1
        g["mql"] += bool(c.mql_at)
        g["agendado"] += bool(c.scheduled_at)
        g["fechado"] += bool(c.closed_at)
        g["quote"] += c.quote_value or 0
        g["deal"] += (c.deal_value or 0) if c.closed_at else 0
        g["conv"] += sum(v.value or 0 for v in data["conversions"].get(c.id, []))
    for key, g in sorted(groups.items(), key=lambda x: -x[1]["leads"]):
        wc.append([*key, g["leads"], g["mql"], g["agendado"], g["fechado"], g["quote"], g["deal"], g["conv"]])
        for col in (9, 10, 11):
            wc.cell(row=wc.max_row, column=col).number_format = BRL_FORMAT
    _autosize(wc)
    wc.freeze_panes = "A2"

    # --- Leads ----------------------------------------------------------------
    wl = wb.create_sheet("Leads")
    head = [
        "Chegou em", "Cliente", "Nome", "Telefone", "Origem", "Campanha", "Conjunto", "Anúncio",
        "Título do anúncio", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
        "Etapa atual", "1ª resposta (min)", "MQL em", "Agendado/orçamento em", "Compareceu em", "Fechado em",
        "Perdido em", "Valor orçamento", "Valor fechamento", "Conversões enviadas", "Valor conversões",
        "IA: temperatura", "IA: MQL", "IA: nota do atendimento", "IA: resumo", "Formulário", "Primeira mensagem",
        "Nota",
    ]
    wl.append(head)
    _style_header(wl, 1, len(head))
    for c, s in data["leads"]:
        line_labels = data["labels"].get(c.wa_number_id) or funnel.LABELS
        utm = c.utm or {}
        convs = data["conversions"].get(c.id, [])
        an = data["analyses"].get(c.id)
        wl.append([
            _local(c.whatsapp_arrived_at or c.created_at),
            numbers[c.wa_number_id].label if c.wa_number_id in numbers else "",
            c.name or "",
            c.phone_e164 or c.wa_id,
            _platform_label(c, s),
            s.get("campaign_name") or "",
            s.get("adset_name") or "",
            s.get("ad_name") or s.get("ad_id") or "",
            c.ad_headline or "",
            utm.get("utm_source") or "",
            utm.get("utm_medium") or "",
            utm.get("utm_campaign") or "",
            utm.get("utm_content") or "",
            utm.get("utm_term") or "",
            line_labels.get(c.stage or "novo", c.stage),
            _response_minutes(c),
            _local(c.mql_at),
            _local(c.scheduled_at),
            _local(c.attended_at),
            _local(c.closed_at),
            _local(c.lost_at),
            c.quote_value,
            c.deal_value if c.closed_at else None,
            ", ".join(f"{v.event_name}" + (f" (R$ {v.value:,.2f})" if v.value else "") for v in convs),
            sum(v.value or 0 for v in convs) or None,
            (an.temperature or "") if an else "",
            {True: "Sim", False: "Não"}.get(an.is_mql, "") if an else "",
            an.score if an else None,
            (an.summary or "") if an else "",
            _form_text(data["forms"].get(c.id, [])),
            c.first_message or "",
            c.note or "",
        ])
        r = wl.max_row
        for col in (1, 17, 18, 19, 20, 21):
            wl.cell(row=r, column=col).number_format = "dd/mm/yyyy hh:mm"
        for col in (22, 23, 25):
            wl.cell(row=r, column=col).number_format = BRL_FORMAT
    _autosize(wl, max_width=48)
    wl.freeze_panes = "D2"
    wl.auto_filter.ref = wl.dimensions

    # --- Por dia --------------------------------------------------------------
    wd = wb.create_sheet("Por dia")
    head = ["Dia", "Leads de anúncio", f"{label('agendado')}", f"{label('fechado')}", "Valor fechado"]
    wd.append(head)
    _style_header(wd, 1, len(head))
    day = data["start"]
    while day <= data["end"]:
        def same(stamp):
            loc = _local(stamp)
            return loc is not None and loc.date() == day
        leads_day = sum(1 for c, _ in data["leads"] if same(c.whatsapp_arrived_at or c.created_at))
        sched = sum(1 for c, _ in data["leads"] if same(c.scheduled_at))
        closed = [c for c, _ in data["leads"] if same(c.closed_at)]
        wd.append([day, leads_day, sched, len(closed), sum(c.deal_value or 0 for c in closed)])
        wd.cell(row=wd.max_row, column=1).number_format = "dd/mm/yyyy (ddd)"
        wd.cell(row=wd.max_row, column=5).number_format = BRL_FORMAT
        day += timedelta(days=1)
    _autosize(wd, {1: 18})

    _no_formulas(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
