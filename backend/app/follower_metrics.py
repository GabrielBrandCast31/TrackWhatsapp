"""Campanhas de seguidores/perfil: gasto, visitas ao perfil e novos seguidores.

Sai da Insights API da conta de anuncios, no nivel de conjunto e dia a dia:

    GET /{act_id}/insights?level=adset&time_increment=1
        &fields=...,spend,instagram_profile_visits,instagram_profile_follow,actions

`instagram_profile_visits` e `instagram_profile_follow` sao os numeros que o
Gerenciador de Anuncios mostra como "Visitas ao perfil do Instagram" e
"Seguidores do Instagram". Curtida de Pagina do Facebook vem em `actions`
(`like`).

O que e "campanha de seguidores" e decidido pela meta de otimizacao do conjunto
(`GOALS`) — e o filtro que a propria Meta aplica (`adset.optimization_goal`).
Com `all=True` vem tudo que gastou no periodo, para comparar.

So o token DA PROPRIA LINHA e usado: o global da agencia enxerga as contas de
todos os clientes.
"""

import hashlib
import json
import time
from collections import defaultdict
from datetime import date, timedelta

import httpx

from app.services import meta_app

GRAPH = "https://graph.facebook.com"

# metas de otimizacao de campanha de perfil/seguidores (atuais e legadas)
GOALS = ("PROFILE_VISIT", "VISIT_INSTAGRAM_PROFILE", "PROFILE_AND_PAGE_ENGAGEMENT", "PAGE_LIKES")
GOAL_LABEL = {
    "PROFILE_VISIT": "Visitas ao perfil",
    "VISIT_INSTAGRAM_PROFILE": "Visitas ao perfil",
    "PROFILE_AND_PAGE_ENGAGEMENT": "Perfil e Página",
    "PAGE_LIKES": "Curtidas na Página",
}
FIELDS = (
    "campaign_id,campaign_name,adset_id,adset_name,optimization_goal,objective,"
    "spend,impressions,instagram_profile_visits,instagram_profile_follow,actions"
)
MAX_DAYS = 366
MAX_ROWS = 20000
CACHE_TTL = 300
ACCOUNT_KEY = "followers_ad_account_id"   # em WaNumber.overrides: a conta fixada da linha

_cache: dict[tuple, tuple[float, dict]] = {}


class FollowerError(Exception):
    pass


def line_token(overrides: dict, conn_token: str | None = None) -> str:
    own = overrides or {}
    return (str(own.get("meta_ads_token") or "") or str(own.get("meta_capi_token") or "") or conn_token or "").strip()


def period(since: str | None, until: str | None, today: date | None = None) -> tuple[date, date]:
    today = today or date.today()
    try:
        end = date.fromisoformat(until) if until else today
        start = date.fromisoformat(since) if since else end - timedelta(days=29)
    except ValueError as exc:
        raise FollowerError("Data inválida: use AAAA-MM-DD.") from exc
    if start > end:
        start, end = end, start
    if (end - start).days + 1 > MAX_DAYS:
        raise FollowerError(f"Período máximo de {MAX_DAYS} dias.")
    return start, end


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _ratio(a: float, b: float) -> float | None:
    return round(a / b, 4) if b else None


def _metrics(spend: float, impressions: float, visits: float, follows: float, likes: float) -> dict:
    return {
        "spend": round(spend, 2),
        "impressions": int(impressions),
        "visits": int(visits),
        "follows": int(follows),
        "page_likes": int(likes),
        "cost_per_visit": _ratio(spend, visits),
        "cost_per_follow": _ratio(spend, follows),
        "follow_rate": _ratio(follows, visits),     # seguidores / visitas
        "cpm": _ratio(spend * 1000, impressions),
    }


def aggregate(rows: list[dict], start: date, end: date) -> dict:
    """Linhas da Insights (conjunto x dia) -> totais, serie diaria, campanhas e conjuntos."""
    tot = [0.0] * 5
    days: dict[str, list[float]] = defaultdict(lambda: [0.0] * 5)
    camps: dict[str, dict] = {}
    for r in rows:
        likes = sum(_num(a.get("value")) for a in r.get("actions") or [] if a.get("action_type") == "like")
        vals = (_num(r.get("spend")), _num(r.get("impressions")), _num(r.get("instagram_profile_visits")),
                _num(r.get("instagram_profile_follow")), likes)
        for i, v in enumerate(vals):
            tot[i] += v
            days[r.get("date_start") or ""][i] += v
        cid = r.get("campaign_id") or "?"
        c = camps.setdefault(cid, {"id": cid, "name": r.get("campaign_name") or cid,
                                   "objective": r.get("objective"), "sums": [0.0] * 5, "adsets": {}, "goals": set()})
        goal = r.get("optimization_goal")
        if goal:
            c["goals"].add(goal)
        aid = r.get("adset_id") or "?"
        a = c["adsets"].setdefault(aid, {"id": aid, "name": r.get("adset_name") or aid, "goal": goal, "sums": [0.0] * 5})
        for i, v in enumerate(vals):
            c["sums"][i] += v
            a["sums"][i] += v

    daily = []
    d = start
    while d <= end:
        key = d.isoformat()
        daily.append({"date": key, **_metrics(*days.get(key, [0.0] * 5))})
        d += timedelta(days=1)

    campaigns = []
    for c in camps.values():
        adsets = [{"id": a["id"], "name": a["name"], "goal": a["goal"],
                   "goal_label": GOAL_LABEL.get(a["goal"] or "", a["goal"]), **_metrics(*a["sums"])}
                  for a in c["adsets"].values()]
        adsets.sort(key=lambda x: -x["spend"])
        goals = sorted(c["goals"])
        campaigns.append({"id": c["id"], "name": c["name"], "objective": c["objective"],
                          "goals": [GOAL_LABEL.get(g, g) for g in goals],
                          "follower_goal": any(g in GOALS for g in goals),
                          **_metrics(*c["sums"]), "adsets": adsets})
    campaigns.sort(key=lambda x: -x["spend"])
    return {"totals": _metrics(*tot), "daily": daily, "campaigns": campaigns}


def _cached(key: tuple, refresh: bool):
    hit = _cache.get(key)
    if hit and not refresh and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    return None


def _store(key: tuple, value):
    if len(_cache) > 300:
        _cache.clear()
    _cache[key] = (time.monotonic(), value)
    return value


async def _get(client: httpx.AsyncClient, url: str, params: dict, cfg: dict, token: str) -> dict:
    """GET na Graph com o token no cabecalho: URL com token acaba em log (httpx, proxy)."""
    headers = {"Authorization": f"Bearer {token}"}

    async def once(p):
        try:
            resp = await client.get(url, params=p, headers=headers)
        except httpx.HTTPError as exc:
            raise FollowerError(f"Não consegui falar com a Graph API: {type(exc).__name__}") from exc
        try:
            return resp.json()
        except ValueError as exc:
            raise FollowerError(f"Resposta inválida da Graph API (HTTP {resp.status_code}).") from exc

    proof = meta_app.proof_params(cfg, token)
    body = await once({**params, **proof})
    if proof and meta_app.is_proof_error(body):
        body = await once(params)
    if isinstance(body, dict) and "error" in body:
        err = body["error"] or {}
        msg = err.get("error_user_msg") or err.get("message") or "Erro desconhecido."
        raise FollowerError(f"{msg} (code {err.get('code')})")
    return body if isinstance(body, dict) else {}


async def accounts(cfg: dict, token: str) -> list[dict]:
    version = cfg.get("graph_version") or "v21.0"
    async with httpx.AsyncClient(timeout=20) as client:
        body = await _get(client, f"{GRAPH}/{version}/me/adaccounts", {
            "fields": "id,name,currency,account_status", "limit": 100}, cfg, token)
    return [{"id": a["id"], "name": a.get("name") or a["id"], "currency": a.get("currency") or "BRL",
             "active": a.get("account_status") == 1} for a in body.get("data") or []]


async def insights(cfg: dict, token: str, account_id: str, start: date, end: date, all_campaigns: bool) -> list[dict]:
    version = cfg.get("graph_version") or "v21.0"
    params = {
        "level": "adset",
        "time_increment": "1",
        "time_range": json.dumps({"since": start.isoformat(), "until": end.isoformat()}),
        "fields": FIELDS,
        "limit": 500,
    }
    if not all_campaigns:
        params["filtering"] = json.dumps(
            [{"field": "adset.optimization_goal", "operator": "IN", "value": list(GOALS)}]
        )
    rows: list[dict] = []
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            body = await _get(client, f"{GRAPH}/{version}/{account_id}/insights", params, cfg, token)
            rows.extend(body.get("data") or [])
            paging = body.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after")
            # pagina pelo cursor (nao pela url `next`, que traz o token embutido)
            if not paging.get("next") or not after or len(rows) >= MAX_ROWS:
                return rows
            params = {**params, "after": after}


def visible_accounts(accs: list[dict], fixed: str | None, is_admin: bool) -> list[dict]:
    """Contas que esta pessoa pode consultar pela linha.

    O token da linha pode enxergar contas de outros clientes (usuario do sistema da
    agencia). Por isso quem nao e admin so ve a conta fixada na linha — ou a unica
    que o token enxerga. O admin ve todas, para escolher qual fixar.
    """
    if is_admin:
        return accs
    if fixed:
        return [a for a in accs if a["id"] == fixed]
    return accs if len(accs) == 1 else []


async def report(number_id: int, cfg: dict, token: str, *, since: str | None, until: str | None,
                 account: str | None, all_campaigns: bool, fixed: str | None = None,
                 is_admin: bool = False, refresh: bool = False) -> dict:
    if not token:
        raise FollowerError("Sem token de anúncios nesta linha: preencha em Rastreamento → Meta (precisa de ads_read).")
    start, end = period(since, until)

    tkey = hashlib.sha256(token.encode()).hexdigest()[:16]
    accs = _cached(("acc", tkey), refresh)
    if accs is None:
        accs = _store(("acc", tkey), await accounts(cfg, token))
    if not accs:
        raise FollowerError("O token desta linha não enxerga nenhuma conta de anúncios.")
    # conta fixada que o token nao ve mais: so o admin "solta" (para escolher outra);
    # quem nao e admin fica sem nada ate fixarem de novo — nunca cai na outra conta
    if is_admin and fixed and fixed not in {a["id"] for a in accs}:
        fixed = None
    allowed = visible_accounts(accs, fixed, is_admin)
    if not allowed:
        raise FollowerError("Um administrador precisa escolher a conta de anúncios desta linha nesta tela "
                            "(o token enxerga mais de uma conta, ou a conta fixada não aparece mais).")
    by_id = {a["id"]: a for a in allowed}
    account = account or (fixed if fixed in by_id else None)
    if account and account not in by_id:
        raise FollowerError("Conta de anúncios fora do alcance desta linha.")
    chosen = [by_id[account]] if account else allowed

    rows: list[dict] = []
    per_account: dict[str, int] = {}
    for acc in chosen:
        key = ("ins", tkey, acc["id"], start, end, all_campaigns)
        got = _cached(key, refresh)
        if got is None:
            got = _store(key, await insights(cfg, token, acc["id"], start, end, all_campaigns))
        per_account[acc["id"]] = len(got)
        rows.extend({**r, "_account": acc["id"]} for r in got)

    out = aggregate(rows, start, end)
    camp_acc = {r.get("campaign_id"): r["_account"] for r in rows}
    for c in out["campaigns"]:
        c["account_id"] = camp_acc.get(c["id"])
    currencies = {a["currency"] for a in chosen}
    out.update({
        "since": start.isoformat(),
        "until": end.isoformat(),
        "accounts": allowed,
        "account": account,
        "fixed_account": fixed,
        "can_choose": is_admin,
        "accounts_with_data": [a for a, n in per_account.items() if n],
        "currency": currencies.pop() if len(currencies) == 1 else None,
        "all": all_campaigns,
        "fetched_at": int(time.time()),
    })
    return out


async def check_account(cfg: dict, token: str, account_id: str) -> dict:
    """A conta existe no alcance do token? Usado ao fixar a conta da linha."""
    for a in await accounts(cfg, token):
        if a["id"] == account_id:
            return a
    raise FollowerError("Conta de anúncios fora do alcance do token desta linha.")
