import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'

import { metaApi, type FollowerCampaign, type FollowerMetrics, type FollowerReport } from '../api'
import { useNumber } from '../numberContext'
import { Banner, Button, Card, Empty, Info, Input, Select, Toggle } from '../ui'

/** Campanhas de ganho de seguidores: gasto, custo por visita ao perfil e por novo seguidor.
 *
 *  Os números vêm da Insights API da conta de anúncios, com o token de anúncios
 *  da própria linha (Rastreamento → Meta). "Campanha de seguidores" = conjunto
 *  otimizado para visita ao perfil / perfil e Página / curtidas na Página.
 */

const PRESETS = [
  { days: 7, label: '7 dias' },
  { days: 14, label: '14 dias' },
  { days: 30, label: '30 dias' },
  { days: 90, label: '90 dias' },
]

type ChartKey = 'follows' | 'visits' | 'spend' | 'cost_per_follow'
const CHART: Record<ChartKey, { label: string; money?: boolean }> = {
  follows: { label: 'Novos seguidores' },
  visits: { label: 'Visitas ao perfil' },
  spend: { label: 'Gasto', money: true },
  cost_per_follow: { label: 'Custo por seguidor', money: true },
}

function iso(d: Date) {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

function daysAgo(n: number) {
  const d = new Date()
  d.setDate(d.getDate() - n)
  return iso(d)
}

function fmtMoney(v: number | null | undefined, currency: string | null) {
  if (v === null || v === undefined) return '—'
  return v.toLocaleString('pt-BR', { style: 'currency', currency: currency || 'BRL', maximumFractionDigits: 2 })
}

function fmtInt(v: number | null | undefined) {
  return v === null || v === undefined ? '—' : v.toLocaleString('pt-BR')
}

function fmtPct(v: number | null | undefined) {
  return v === null || v === undefined ? '—' : `${(v * 100).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%`
}

function shortDate(s: string) {
  const [, m, d] = s.split('-')
  return `${d}/${m}`
}

function Kpi({ label, value, hint, accent }: { label: string; value: string; hint?: string; accent?: boolean }) {
  return (
    <div className="rounded-xl border border-ink-800 bg-ink-900 px-4 py-3">
      <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide text-ink-500">
        {label}
        {hint && <Info text={hint} />}
      </div>
      <div className={`mt-1 text-xl font-semibold tabular-nums ${accent ? 'text-wa-500' : 'text-ink-100'}`}>{value}</div>
    </div>
  )
}

function DailyChart({ data, metric, currency }: { data: FollowerReport['daily']; metric: ChartKey; currency: string | null }) {
  const [hover, setHover] = useState<number | null>(null)
  const values = data.map((d) => d[metric] ?? 0)
  const max = Math.max(...values, 0)
  const spec = CHART[metric]
  const fmt = (v: number | null) => (spec.money ? fmtMoney(v, currency) : fmtInt(v))
  const h = hover !== null ? data[hover] : null
  const labelEvery = Math.max(1, Math.ceil(data.length / 10))

  if (!max) return <Empty>Nada de {spec.label.toLowerCase()} no período.</Empty>

  return (
    <div>
      <div className="mb-2 h-10 text-xs text-ink-300">
        {h ? (
          <div className="flex flex-wrap gap-x-4 gap-y-0.5 tabular-nums">
            <span className="font-semibold text-ink-100">{shortDate(h.date)}</span>
            <span>Gasto {fmtMoney(h.spend, currency)}</span>
            <span>Visitas {fmtInt(h.visits)}</span>
            <span>Seguidores {fmtInt(h.follows)}</span>
            <span>Custo/visita {fmtMoney(h.cost_per_visit, currency)}</span>
            <span>Custo/seguidor {fmtMoney(h.cost_per_follow, currency)}</span>
          </div>
        ) : (
          <span className="text-ink-500">
            Máximo no dia: <span className="tabular-nums text-ink-300">{fmt(max)}</span> · passe o mouse nas barras para ver o dia
          </span>
        )}
      </div>
      <div className="relative h-44 border-b border-ink-700" onMouseLeave={() => setHover(null)}>
        <div className="pointer-events-none absolute inset-x-0 top-0 border-t border-dashed border-ink-800" />
        <div className="pointer-events-none absolute inset-x-0 top-1/2 border-t border-dashed border-ink-800" />
        <div className="absolute inset-0 flex items-end gap-[2px]">
          {data.map((d, i) => {
            const v = d[metric] ?? 0
            return (
              <div
                key={d.date}
                className="flex h-full flex-1 cursor-default items-end"
                onMouseEnter={() => setHover(i)}
                role="img"
                aria-label={`${shortDate(d.date)}: ${fmt(d[metric])}`}
              >
                <div
                  className={`w-full rounded-t-[4px] transition-colors ${hover === i ? 'bg-wa-400' : 'bg-wa-500'}`}
                  style={{ height: v ? `${Math.max(2, (v / max) * 100)}%` : 0 }}
                />
              </div>
            )
          })}
        </div>
      </div>
      <div className="mt-1 flex gap-[2px] text-[10px] text-ink-500">
        {data.map((d, i) => (
          <div key={d.date} className="flex-1 overflow-visible whitespace-nowrap text-center">
            {i % labelEvery === 0 ? shortDate(d.date) : ''}
          </div>
        ))}
      </div>
    </div>
  )
}

function csvCell(v: string | number | null | undefined) {
  const s = v === null || v === undefined ? '' : String(v)
  const safe = /^[=+\-@\t\r]/.test(s) ? `'${s}` : s
  return `"${safe.replace(/"/g, '""')}"`
}

function exportCsv(rep: FollowerReport, label: string) {
  const head = ['Campanha', 'Conjunto', 'Meta de otimização', 'Gasto', 'Impressões', 'Visitas ao perfil',
    'Custo por visita', 'Novos seguidores', 'Custo por seguidor', 'Seguidores/visitas', 'Curtidas na Página']
  const num = (v: number | null) => (v === null ? '' : String(v).replace('.', ','))
  const row = (c: string, a: string, goal: string, m: FollowerMetrics) => [c, a, goal, num(m.spend), m.impressions, m.visits,
    num(m.cost_per_visit), m.follows, num(m.cost_per_follow), num(m.follow_rate), m.page_likes]
  const lines: (string | number)[][] = [head]
  for (const c of rep.campaigns) {
    lines.push(row(c.name, '(total da campanha)', c.goals.join(' / '), c))
    for (const a of c.adsets) lines.push(row(c.name, a.name, a.goal_label ?? '', a))
  }
  lines.push(row('TOTAL', '', '', rep.totals))
  const text = '\ufeff' + lines.map((l) => l.map(csvCell).join(';')).join('\r\n')
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = `seguidores-${label}-${rep.since}_a_${rep.until}.csv`.replace(/[^\w.-]+/g, '-')
  a.click()
  URL.revokeObjectURL(url)
}

function MetricCells({ m, currency }: { m: FollowerMetrics; currency: string | null }) {
  return (
    <>
      <td className="px-3 py-2 text-right tabular-nums">{fmtMoney(m.spend, currency)}</td>
      <td className="px-3 py-2 text-right tabular-nums">{fmtInt(m.visits)}</td>
      <td className="px-3 py-2 text-right tabular-nums">{fmtMoney(m.cost_per_visit, currency)}</td>
      <td className="px-3 py-2 text-right tabular-nums">{fmtInt(m.follows)}</td>
      <td className="px-3 py-2 text-right font-semibold tabular-nums text-ink-100">{fmtMoney(m.cost_per_follow, currency)}</td>
      <td className="px-3 py-2 text-right tabular-nums">{fmtPct(m.follow_rate)}</td>
    </>
  )
}

function CampaignTable({ rows, currency, totals }: { rows: FollowerCampaign[]; currency: string | null; totals: FollowerMetrics }) {
  const [open, setOpen] = useState<Set<string>>(new Set())
  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[760px] text-sm text-ink-300">
        <thead>
          <tr className="border-b border-ink-800 text-left text-[11px] uppercase tracking-wide text-ink-500">
            <th className="px-3 py-2 font-medium">Campanha</th>
            <th className="px-3 py-2 text-right font-medium">Gasto</th>
            <th className="px-3 py-2 text-right font-medium">Visitas ao perfil</th>
            <th className="px-3 py-2 text-right font-medium">Custo/visita</th>
            <th className="px-3 py-2 text-right font-medium">Novos seguidores</th>
            <th className="px-3 py-2 text-right font-medium">Custo/seguidor</th>
            <th className="px-3 py-2 text-right font-medium">Seguidores/visitas</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c) => (
            <Fragment key={c.id}>
              <tr className="cursor-pointer border-b border-ink-800/60 hover:bg-ink-850" onClick={() => toggle(c.id)}>
                <td className="px-3 py-2">
                  <div className="flex items-center gap-2">
                    <span className="w-3 text-ink-500">{c.adsets.length ? (open.has(c.id) ? '▾' : '▸') : ''}</span>
                    <div className="min-w-0">
                      <div className="truncate text-ink-100" title={c.name}>{c.name}</div>
                      <div className="text-[11px] text-ink-500">
                        {c.goals.join(' / ') || '—'} · {c.adsets.length} conjunto{c.adsets.length === 1 ? '' : 's'}
                      </div>
                    </div>
                  </div>
                </td>
                <MetricCells m={c} currency={currency} />
              </tr>
              {open.has(c.id) &&
                c.adsets.map((a) => (
                  <tr key={a.id} className="border-b border-ink-800/40 bg-ink-950/40 text-xs">
                    <td className="py-1.5 pl-10 pr-3">
                      <div className="truncate" title={a.name}>{a.name}</div>
                      <div className="text-[11px] text-ink-500">{a.goal_label ?? '—'}</div>
                    </td>
                    <MetricCells m={a} currency={currency} />
                  </tr>
                ))}
            </Fragment>
          ))}
          <tr className="text-ink-100">
            <td className="px-3 py-2 font-semibold">Total</td>
            <MetricCells m={totals} currency={currency} />
          </tr>
        </tbody>
      </table>
    </div>
  )
}

export default function Followers() {
  const { numberId, current } = useNumber()
  const [since, setSince] = useState(daysAgo(29))
  const [until, setUntil] = useState(iso(new Date()))
  const [account, setAccount] = useState('')
  const [all, setAll] = useState(false)
  const [rep, setRep] = useState<FollowerReport | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [metric, setMetric] = useState<ChartKey>('follows')

  useEffect(() => {
    setAccount('')
    setRep(null)
  }, [numberId])

  const load = useCallback(
    async (refresh = false) => {
      if (numberId === undefined) return
      setLoading(true)
      setError(null)
      try {
        setRep(await metaApi.followers(numberId, { since, until, account: account || undefined, all, refresh }))
      } catch (e) {
        setError((e as Error).message)
        setRep(null)
      } finally {
        setLoading(false)
      }
    },
    [numberId, since, until, account, all],
  )

  useEffect(() => {
    load()
  }, [load])

  const [fixing, setFixing] = useState(false)
  const fixAccount = async (id: string | null) => {
    if (numberId === undefined) return
    setFixing(true)
    try {
      await metaApi.fixFollowersAccount(numberId, id)
      setAccount(id ?? '')
      await load(false)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setFixing(false)
    }
  }

  const preset = (days: number) => {
    setSince(daysAgo(days - 1))
    setUntil(iso(new Date()))
  }
  const activePreset = until === iso(new Date()) ? PRESETS.find((p) => since === daysAgo(p.days - 1))?.days : undefined

  const currency = rep?.currency ?? null
  const t = rep?.totals
  const label = current?.label ?? `linha-${numberId}`
  const best = useMemo(
    () => rep?.campaigns.filter((c) => c.cost_per_follow !== null).sort((a, b) => a.cost_per_follow! - b.cost_per_follow!)[0],
    [rep],
  )

  if (numberId === undefined) {
    return <Empty>Escolha uma linha (cliente) no topo para ver as campanhas de seguidores.</Empty>
  }

  return (
    <div className="space-y-5">
      <Card
        title="Campanhas de seguidores"
        subtitle="Gasto, custo por visita ao perfil e custo por novo seguidor — direto do Gerenciador de Anúncios"
        actions={
          <>
            <Button size="sm" onClick={() => load(true)} disabled={loading}>
              {loading ? 'Carregando…' : 'Atualizar'}
            </Button>
            <Button size="sm" onClick={() => rep && exportCsv(rep, label)} disabled={!rep || !rep.campaigns.length}>
              Exportar CSV
            </Button>
          </>
        }
      >
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex gap-1">
            {PRESETS.map((p) => (
              <button
                key={p.days}
                type="button"
                onClick={() => preset(p.days)}
                className={`rounded-lg border px-2.5 py-1.5 text-xs ${
                  activePreset === p.days
                    ? 'border-wa-500/50 bg-wa-900/40 text-wa-500'
                    : 'border-ink-700 bg-ink-850 text-ink-300 hover:border-ink-500'
                }`}
              >
                {p.label}
              </button>
            ))}
          </div>
          <label className="text-xs text-ink-500">
            De
            <Input type="date" value={since} max={until} onChange={(e) => e.target.value && setSince(e.target.value)} />
          </label>
          <label className="text-xs text-ink-500">
            Até
            <Input type="date" value={until} min={since} onChange={(e) => e.target.value && setUntil(e.target.value)} />
          </label>
          {rep && rep.accounts.length > 1 && (
            <label className="min-w-[220px] text-xs text-ink-500">
              Conta de anúncios
              <Select value={rep.account ?? ''} onChange={(e) => setAccount(e.target.value)}>
                {!rep.fixed_account && <option value="">Todas ({rep.accounts.length})</option>}
                {rep.accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                    {a.id === rep.fixed_account ? ' (fixada)' : ''}
                    {rep.accounts_with_data.includes(a.id) ? ' •' : ''}
                    {a.active ? '' : ' (inativa)'}
                  </option>
                ))}
              </Select>
            </label>
          )}
          {rep?.can_choose && rep.accounts.length > 1 && (
            <div className="pb-0.5">
              {rep.account && rep.account !== rep.fixed_account ? (
                <Button size="sm" onClick={() => fixAccount(rep.account)} disabled={fixing}>
                  Fixar esta conta na linha
                </Button>
              ) : rep.fixed_account ? (
                <Button size="sm" onClick={() => fixAccount(null)} disabled={fixing}>
                  Soltar conta fixada
                </Button>
              ) : null}
            </div>
          )}
          <div className="pb-1.5">
            <Toggle
              checked={all}
              onChange={setAll}
              label="Incluir todas as campanhas"
            />
          </div>
        </div>
        <p className="mt-3 text-[11px] text-ink-500">
          {all
            ? 'Mostrando todas as campanhas que gastaram no período — visitas e seguidores que elas também trouxeram.'
            : 'Só conjuntos otimizados para visitas ao perfil, perfil e Página ou curtidas na Página.'}{' '}
          Os números usam o token de anúncios desta linha e podem levar algumas horas para fechar no Meta.
          {rep?.can_choose && rep.accounts.length > 1 && !rep.fixed_account &&
            ' O token enxerga mais de uma conta: fixe a conta do cliente para quem não é admin conseguir ver esta tela.'}
        </p>
      </Card>

      {error && <Banner tone="bad">{error}</Banner>}
      {rep && rep.currency === null && (
        <Banner tone="warn">As contas somadas usam moedas diferentes — escolha uma conta para ver os valores certos.</Banner>
      )}

      {loading && !rep && <Empty>Buscando no Meta…</Empty>}

      {rep && t && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            <Kpi label="Gasto" value={fmtMoney(t.spend, currency)} />
            <Kpi label="Visitas ao perfil" value={fmtInt(t.visits)} hint="Visitas ao perfil do Instagram vindas dos anúncios" />
            <Kpi label="Custo por visita" value={fmtMoney(t.cost_per_visit, currency)} hint="Gasto ÷ visitas ao perfil" />
            <Kpi label="Novos seguidores" value={fmtInt(t.follows)} accent hint="Contas que passaram a seguir o perfil do Instagram depois do anúncio" />
            <Kpi label="Custo por seguidor" value={fmtMoney(t.cost_per_follow, currency)} accent hint="Gasto ÷ novos seguidores" />
            <Kpi label="Seguidores / visitas" value={fmtPct(t.follow_rate)} hint="De cada 100 visitas ao perfil, quantas viraram seguidor" />
          </div>

          {!rep.campaigns.length ? (
            <Empty>
              Nenhuma campanha {all ? '' : 'de seguidores '}gastou nesse período
              {rep.account ? ' nesta conta' : ''}.
              {!all && ' Ligue “Incluir todas as campanhas” para ver as demais.'}
            </Empty>
          ) : (
            <>
              <Card
                title="Dia a dia"
                actions={
                  <div className="flex gap-1">
                    {(Object.keys(CHART) as ChartKey[]).map((k) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setMetric(k)}
                        className={`rounded-md border px-2 py-1 text-[11px] ${
                          metric === k ? 'border-wa-500/50 bg-wa-900/40 text-wa-500' : 'border-ink-700 text-ink-300 hover:border-ink-500'
                        }`}
                      >
                        {CHART[k].label}
                      </button>
                    ))}
                  </div>
                }
              >
                <DailyChart data={rep.daily} metric={metric} currency={currency} />
              </Card>

              <Card
                title="Por campanha"
                subtitle={
                  best
                    ? `Menor custo por seguidor: ${best.name} (${fmtMoney(best.cost_per_follow, currency)}). Clique numa campanha para ver os conjuntos.`
                    : 'Clique numa campanha para ver os conjuntos.'
                }
              >
                <CampaignTable rows={rep.campaigns} currency={currency} totals={t} />
                {t.page_likes > 0 && (
                  <p className="mt-3 text-[11px] text-ink-500">
                    Também vieram {fmtInt(t.page_likes)} curtida(s) na Página do Facebook no período.
                  </p>
                )}
              </Card>
            </>
          )}
        </>
      )}
    </div>
  )
}
