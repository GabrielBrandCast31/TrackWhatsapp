import { useCallback, useEffect, useRef, useState } from 'react'

import AccountBar from './AccountBar'
import { api, type EvoInstance, type Stats } from './api'
import { AuthProvider, useAuth } from './authContext'
import {
  IconBoard,
  IconClipboard,
  IconCode,
  IconCrown,
  IconForm,
  IconFunnel,
  IconMegaphone,
  IconMenu,
  IconPlug,
  IconRadar,
  IconRefresh,
  IconRoute,
  IconShield,
  IconTarget,
  IconTrending,
  IconUserPlus,
  IconUsers,
  Logo,
} from './icons'
import Login from './Login'
import { NumberProvider, useNumber } from './numberContext'
import Sidebar from './Sidebar'
import Admin from './tabs/Admin'
import Atendimento from './tabs/Atendimento'
import Attribution from './tabs/Attribution'
import Campaigns from './tabs/Campaigns'
import Conversions from './tabs/Conversions'
import Demands from './tabs/Demands'
import Followers from './tabs/Followers'
import Forms from './tabs/Forms'
import CrmCloud from './tabs/CrmCloud'
import CrmNumber from './tabs/CrmNumber'
import Instances from './tabs/Instances'
import Journeys from './tabs/Journeys'
import Leads from './tabs/Leads'
import SiteTag from './tabs/SiteTag'
import SuperAdmin from './tabs/SuperAdmin'
import Tracking from './tabs/Tracking'

const TABS = [
  { id: 'journeys', label: 'Jornadas', hint: 'Anúncio → site → WhatsApp → lead', Icon: IconRoute },
  { id: 'atendimento', label: 'Atendimento', hint: 'Funil, tempo de resposta e IA', Icon: IconFunnel },
  { id: 'forms', label: 'Formulários', hint: 'Captação com link próprio', Icon: IconForm },
  { id: 'sitetag', label: 'Tag do site', hint: 'TL_ID, eventos e simulador', Icon: IconCode },
  { id: 'crm', label: 'CRM', hint: 'Conversas com a origem', Icon: IconBoard },
  { id: 'campaigns', label: 'Campanhas', hint: 'Disparo de vendas no WhatsApp', Icon: IconMegaphone },
  { id: 'crmcloud', label: 'CRM Cloud API', hint: 'Conversas da API oficial, com a origem', Icon: IconBoard },
  { id: 'instances', label: 'Conexão', hint: 'Evolution (QR) ou Cloud API', Icon: IconPlug },
  { id: 'tracking', label: 'Rastreamento', hint: 'Pixel, regras e ctwa_clid', Icon: IconRadar },
  { id: 'followers', label: 'Seguidores', hint: 'Custo por visita ao perfil e por seguidor', Icon: IconUserPlus },
  { id: 'attribution', label: 'Atribuição', hint: 'Anúncio × conversa', Icon: IconTarget },
  { id: 'leads', label: 'Leads', hint: 'Base de contatos', Icon: IconUsers },
  { id: 'conversions', label: 'Conversões', hint: 'Envios ao Meta', Icon: IconTrending },
  { id: 'demands', label: 'Demandas', hint: 'Painel de tarefas do gestor', Icon: IconClipboard },
  // só admin: o backend recusa as rotas de dentro dela pra perfil de operação
  { id: 'admin', label: 'Admin', hint: 'Usuários e acessos', Icon: IconShield, adminOnly: true },
  // só o dono da plataforma: todos os clientes e o relatório no WhatsApp
  { id: 'superadmin', label: 'Super Admin', hint: 'Todos os clientes e relatório', Icon: IconCrown, superOnly: true },
] as const

type TabId = (typeof TABS)[number]['id']

const COLLAPSE_KEY = 'wa.sidebarCollapsed'
const TAB_KEY = 'wa.tab'

function Stat({ label, value, accent }: { label: string; value: string | number; accent?: boolean }) {
  return (
    <div className="rounded-xl border border-ink-800 bg-ink-900 px-3.5 py-2.5">
      <p className="truncate text-[10px] uppercase tracking-wide text-ink-500">{label}</p>
      <p className={`mt-0.5 text-xl font-semibold tabular-nums ${accent ? 'text-wa-500' : 'text-ink-100'}`}>{value}</p>
    </div>
  )
}

/** Etiqueta do canal da linha: só a Cloud API leva marca — Evolution é o padrão. */
function ChannelTag({ line }: { line: EvoInstance }) {
  if (line.channel !== 'cloud') return null
  return (
    <span className="shrink-0 rounded border border-sky-500/40 bg-sky-500/10 px-1 py-px text-[9.5px] font-semibold uppercase tracking-wide text-sky-300">
      Cloud API
    </span>
  )
}

function lineOnline(line: EvoInstance) {
  return ['open', 'connected'].includes(line.state ?? '')
}

/** Seletor da linha em uso — Evolution e Cloud API juntas. Tudo que as abas mostram passa por ele. */
function NumberPicker() {
  const { numbers, numberId, setNumberId, current, loading } = useNumber()
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])
  useEffect(() => {
    if (!open) setQ('')
  }, [open])

  if (loading) return <span className="hidden text-xs text-ink-500 sm:block">carregando linhas…</span>
  if (numbers.length === 0) {
    return <span className="hidden text-xs text-amber-300 sm:block">nenhuma linha — comece em Conexão</span>
  }

  const dot = (line: EvoInstance | undefined) =>
    !line ? 'bg-ink-500' : lineOnline(line) ? 'bg-wa-500' : 'bg-amber-400'
  const term = q.trim().toLowerCase()
  const shown = numbers.filter(
    (n) => !term || `${n.label} ${n.display_phone_number ?? ''} ${n.channel === 'cloud' ? 'cloud api' : 'evolution'}`
      .toLowerCase()
      .includes(term),
  )
  const pick = (id: number | undefined) => {
    setNumberId(id)
    setOpen(false)
  }

  return (
    <div className="relative" ref={box}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="flex max-w-[280px] items-center gap-2 rounded-lg border border-ink-800 bg-ink-850 py-1.5 pl-2.5 pr-2 text-left hover:border-ink-700"
      >
        <span className={`h-2 w-2 shrink-0 rounded-full ${dot(current)}`} title={current?.state ?? 'visão consolidada'} />
        <span className="hidden text-[10px] uppercase tracking-wide text-ink-500 md:block">Linha</span>
        <span className="min-w-0 truncate text-sm text-ink-100">{current?.label ?? 'Todas as linhas'}</span>
        {current && <ChannelTag line={current} />}
        <span className="shrink-0 text-[10px] text-ink-500">▾</span>
      </button>

      {open && (
        <div
          role="listbox"
          className="absolute right-0 z-40 mt-1.5 w-80 overflow-hidden rounded-xl border border-ink-700 bg-ink-900 shadow-2xl"
        >
          {numbers.length > 6 && (
            <div className="border-b border-ink-800 p-2">
              <input
                autoFocus
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Buscar linha…"
                className="w-full rounded-md border border-ink-800 bg-ink-950 px-2.5 py-1.5 text-sm text-ink-100 placeholder:text-ink-600 focus:border-wa-500/60 focus:outline-none"
              />
            </div>
          )}
          <div className="max-h-[60vh] overflow-y-auto py-1">
            {shown.map((n) => (
              <button
                key={n.id}
                type="button"
                role="option"
                aria-selected={n.id === numberId}
                onClick={() => pick(n.id)}
                className={`flex w-full items-center gap-2.5 px-3 py-2 text-left hover:bg-ink-850 ${
                  n.id === numberId ? 'bg-ink-850' : ''
                }`}
              >
                <span className={`h-2 w-2 shrink-0 rounded-full ${dot(n)}`} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5">
                    <span className={`truncate text-sm ${n.id === numberId ? 'font-semibold text-wa-500' : 'text-ink-100'}`}>
                      {n.label}
                    </span>
                    <ChannelTag line={n} />
                    {!n.active && <span className="shrink-0 text-[10px] text-ink-500">(inativa)</span>}
                  </span>
                  {n.display_phone_number && (
                    <span className="block truncate font-mono text-[11px] text-ink-500">{n.display_phone_number}</span>
                  )}
                </span>
                {n.id === numberId && <span className="shrink-0 text-xs text-wa-500">✓</span>}
              </button>
            ))}
            {shown.length === 0 && <p className="px-3 py-3 text-xs text-ink-500">Nenhuma linha com “{q}”.</p>}
          </div>
          <button
            type="button"
            onClick={() => pick(undefined)}
            className={`w-full border-t border-ink-800 px-3 py-2 text-left text-sm hover:bg-ink-850 ${
              numberId === undefined ? 'font-semibold text-wa-500' : 'text-ink-300'
            }`}
          >
            Todas as linhas
          </button>
        </div>
      )}
    </div>
  )
}

function readTab(): TabId {
  try {
    const saved = localStorage.getItem(TAB_KEY)
    if (saved && TABS.some((t) => t.id === saved)) return saved as TabId
  } catch {
    // navegador sem storage
  }
  return 'journeys'
}

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === '1'
  } catch {
    return false
  }
}

function Shell() {
  const [tab, setTabState] = useState<TabId>(readTab)
  const setTab = (id: TabId) => {
    setTabState(id)
    try {
      localStorage.setItem(TAB_KEY, id)
    } catch {
      // sem storage: a aba volta pra Jornadas no próximo carregamento
    }
  }
  const [stats, setStats] = useState<Stats | null>(null)
  const [collapsed, setCollapsed] = useState(readCollapsed)
  const [menuOpen, setMenuOpen] = useState(false)
  const { numberId } = useNumber()
  const { user, isAdmin, isSuper } = useAuth()
  const tabs = TABS.filter(
    (t) => (isAdmin || !('adminOnly' in t && t.adminOnly)) && (isSuper || !('superOnly' in t && t.superOnly)),
  )
  const active = tabs.find((t) => t.id === tab) ?? tabs[0]

  const refresh = useCallback(() => {
    void api
      .stats(numberId)
      .then(setStats)
      .catch(() => setStats(null))
  }, [numberId])

  useEffect(refresh, [refresh])

  const toggleCollapsed = () =>
    setCollapsed((v) => {
      try {
        localStorage.setItem(COLLAPSE_KEY, v ? '0' : '1')
      } catch {
        // navegador sem storage: a preferência vale só pra sessão atual
      }
      return !v
    })

  return (
    <div className="flex h-full overflow-hidden bg-ink-950">
      <Sidebar
        items={tabs}
        active={active.id}
        onSelect={(id) => setTab(id as TabId)}
        collapsed={collapsed}
        onToggleCollapsed={toggleCollapsed}
        mobileOpen={menuOpen}
        onCloseMobile={() => setMenuOpen(false)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-16 shrink-0 items-center gap-3 border-b border-ink-800 bg-ink-900/80 px-3 backdrop-blur lg:px-6">
          <button
            type="button"
            onClick={() => setMenuOpen(true)}
            aria-label="Abrir menu"
            className="grid h-9 w-9 shrink-0 place-items-center rounded-lg border border-ink-800 text-ink-300 hover:text-ink-100 lg:hidden"
          >
            <IconMenu />
          </button>

          <div className="min-w-0 flex-1">
            <p className="truncate text-sm text-ink-300">
              Olá <span className="font-semibold text-ink-100">{user?.name || user?.username}</span>, seja bem-vindo ao{' '}
              <span className="font-semibold text-wa-500">Rastreador de Jornada do Lead</span>!
            </p>
            <p className="hidden truncate text-[11px] text-ink-500 sm:block">
              Anúncio → site (TL_ID) → clique no WhatsApp → conversa → lead com a origem recuperada
            </p>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <NumberPicker />
            <button
              type="button"
              onClick={refresh}
              title="Atualizar indicadores"
              aria-label="Atualizar indicadores"
              className="grid h-9 w-9 place-items-center rounded-lg border border-ink-800 text-ink-300 transition-colors hover:border-ink-700 hover:text-wa-500"
            >
              <IconRefresh />
            </button>
            <span className="mx-1 hidden h-7 w-px bg-ink-800 sm:block" />
            <AccountBar />
          </div>
        </header>

        <main className="flex-1 overflow-y-auto">
          <div className="mx-auto max-w-[1500px] px-4 py-5 lg:px-6">
            <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
              <div className="flex items-center gap-3">
                <span className="grid h-10 w-10 place-items-center rounded-xl border border-ink-800 bg-ink-900 text-wa-500">
                  <active.Icon className="h-5 w-5" />
                </span>
                <div>
                  <h1 className="text-lg font-semibold tracking-tight text-ink-100">{active.label}</h1>
                  <p className="text-xs text-ink-500">{active.hint}</p>
                </div>
              </div>
            </div>

            {/* super admin e demandas têm os próprios números no topo */}
            {stats && active.id !== 'superadmin' && active.id !== 'demands' && active.id !== 'followers' && (
              <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
                <Stat label="Jornadas no site" value={stats.journeys ?? 0} />
                <Stat label="Cliques no WhatsApp" value={stats.whatsapp_clicks ?? 0} />
                <Stat label="Leads com jornada" value={stats.journey_leads ?? 0} accent />
                <Stat label="Leads" value={stats.contacts} />
                <Stat label="Com atribuição" value={stats.attributed_contacts} accent />
                <Stat label="Conversões" value={stats.conversions} />
              </div>
            )}

            {tab === 'journeys' && <Journeys />}
            {tab === 'sitetag' && <SiteTag />}
            {tab === 'forms' && <Forms />}
            {tab === 'atendimento' && <Atendimento />}
            {tab === 'instances' && <Instances onChanged={refresh} />}
            {tab === 'tracking' && <Tracking onChanged={refresh} />}
            {tab === 'attribution' && <Attribution />}
            {tab === 'followers' && <Followers />}
            {tab === 'crm' && <CrmNumber onChanged={refresh} />}
            {tab === 'crmcloud' && <CrmCloud onChanged={refresh} />}
            {tab === 'campaigns' && <Campaigns />}
            {tab === 'leads' && <Leads onChanged={refresh} />}
            {tab === 'conversions' && <Conversions onChanged={refresh} />}
            {tab === 'demands' && <Demands />}
            {tab === 'admin' && isAdmin && <Admin onChanged={refresh} />}
            {tab === 'superadmin' && isSuper && <SuperAdmin />}
          </div>
        </main>
      </div>
    </div>
  )
}

/** Nada carrega antes do login: as chamadas de dentro do painel só existem
 *  depois que há um token — senão o primeiro render dispara uma enxurrada de 401. */
function Gate() {
  const { user, checking } = useAuth()

  if (checking) {
    return (
      <div className="flex min-h-full flex-col items-center justify-center gap-3">
        <Logo className="h-11 w-11 animate-pulse" />
        <p className="text-sm text-ink-500">carregando…</p>
      </div>
    )
  }
  if (!user) return <Login />

  return (
    <NumberProvider>
      <Shell />
    </NumberProvider>
  )
}

export default function App() {
  return (
    <AuthProvider>
      <Gate />
    </AuthProvider>
  )
}
