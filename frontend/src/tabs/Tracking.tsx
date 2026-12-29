import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import {
  crmApi,
  evolutionApi,
  rulesApi,
  type CampaignOverview,
  type EvoInstance,
  type KeywordRule,
  type CloseEventsConfig,
  type FollowupConfig,
  type FollowupStep,
  type CrmStage,
  type LineCustomEvent,
  type MetaAppCheck,
  type MetaTestLead,
  type MetaTestResult,
  type RuleCatalog,
  type SimulationResult,
} from '../api'
import EventPicker, { customEventError } from '../EventPicker'
import { RevealSecret } from '../RevealSecret'
import { forgetLineCustomEvents, useLineCustomEvents } from '../lineEvents'
import { useFunnelConfig } from '../funnel'
import { useNumber } from '../numberContext'
import MetaConnect from './MetaConnect'
import {
  Badge,
  Banner,
  Button,
  Card,
  Empty,
  Field,
  Info,
  Input,
  RadioGroup,
  Select,
  Textarea,
  Toggle,
  TrashButton,
  money,
  when,
} from '../ui'

type Draft = {
  event_name: string
  keyword: string
  match_mode: 'broad' | 'exact'
  direction: 'attendant' | 'customer' | 'any'
  value_mode: 'none' | 'fixed' | 'extract'
  value_fixed: number | null
  currency: string
  require_attribution: boolean
  once_per_contact: boolean
  is_test: boolean
  active: boolean
  set_stage: string | null
}

const NEW_RULE: Draft = {
  event_name: 'Lead',
  keyword: '',
  match_mode: 'exact',
  direction: 'attendant',
  value_mode: 'none',
  value_fixed: null,
  currency: 'BRL',
  require_attribution: true,
  once_per_contact: true,
  is_test: false,
  active: true,
  set_stage: null,
}

function toDraft(rule: KeywordRule): Draft {
  return {
    event_name: rule.event_name,
    keyword: rule.keyword,
    match_mode: rule.match_mode,
    direction: rule.direction,
    value_mode: rule.value_mode,
    value_fixed: rule.value_fixed,
    currency: rule.currency,
    require_attribution: rule.require_attribution,
    once_per_contact: rule.once_per_contact,
    is_test: rule.is_test,
    active: rule.active,
    set_stage: rule.set_stage ?? null,
  }
}

/** Pixel + token da Conversions API da linha selecionada. */
function MetaDestination({ instance, onSaved, onConfigured }: {
  instance: EvoInstance
  onSaved: () => Promise<void>
  /** salvou dados do Pixel: chama o teste rápido */
  onConfigured?: () => void
}) {
  const [draft, setDraft] = useState({
    meta_dataset_id: instance.meta_dataset_id,
    meta_capi_token: '',
    meta_test_event_code: instance.meta_test_event_code,
    meta_page_id: instance.meta_page_id ?? '',
    meta_instagram_id: instance.meta_instagram_id ?? '',
    meta_waba_id: instance.meta_waba_id ?? '',
    meta_ads_token: '',
    meta_app_id: instance.meta_app_id ?? '',
    meta_app_secret: '',
  })
  const [check, setCheck] = useState<MetaAppCheck | null>(null)
  const [checking, setChecking] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'good' | 'bad'; text: string } | null>(null)

  useEffect(() => {
    setDraft({
      meta_dataset_id: instance.meta_dataset_id,
      meta_capi_token: '',
      meta_test_event_code: instance.meta_test_event_code,
      meta_page_id: instance.meta_page_id ?? '',
    meta_instagram_id: instance.meta_instagram_id ?? '',
      meta_waba_id: instance.meta_waba_id ?? '',
      meta_ads_token: '',
      meta_app_id: instance.meta_app_id ?? '',
      meta_app_secret: '',
    })
  }, [instance.id, instance.meta_dataset_id, instance.meta_test_event_code, instance.meta_page_id, instance.meta_instagram_id, instance.meta_waba_id, instance.meta_app_id])

  useEffect(() => setCheck(null), [instance.id])

  const runCheck = async (extend = false) => {
    setChecking(true)
    setMsg(null)
    try {
      const r = await evolutionApi.checkMetaApp(instance.id, extend)
      setCheck(r)
      if (r.extended.length) {
        await onSaved()
        setMsg({ tone: 'good', text: 'Token trocado pelo de longa duração (~60 dias) e salvo na linha.' })
      }
    } catch (e) {
      setMsg({ tone: 'bad', text: (e as Error).message })
    } finally {
      setChecking(false)
    }
  }
  const appSaved = Boolean(instance.meta_app_id) && Boolean(instance.meta_app_secret__set)

  // o evento padrao vai com o WABA. Com Page ID ou ID do Instagram sai tambem o
  // formato `page_id` + ctwa_clid (destino meta_capi_page), que dispensa o WABA —
  // qualquer um dos tres deixa a linha pronta.
  // o WABA da conexao Cloud API nao e usado: so vale o preenchido aqui
  const hasBusinessId = Boolean(instance.meta_waba_id || instance.meta_page_id || instance.meta_instagram_id)
  const ready = Boolean(instance.meta_dataset_id) && instance.meta_capi_token__set && hasBusinessId

  return (
    <Card
      title="Meta — Pixel e token da API"
      subtitle={`Para onde as conversões de ${instance.label} são enviadas.`}
      actions={ready ? <Badge tone="good">destino pronto</Badge> : <Badge tone="warn">incompleto</Badge>}
    >
      <div className="space-y-4">
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Pixel / Dataset ID" hint="Events Manager → sua fonte de dados → Configurações.">
            <Input
              value={draft.meta_dataset_id}
              placeholder="1234567890123456"
              onChange={(e) => setDraft({ ...draft, meta_dataset_id: e.target.value })}
            />
          </Field>
          <Field
            label="Token da API de Conversões"
            hint={
              instance.meta_capi_token__set
                ? `Salvo (${instance.meta_capi_token__hint}). Deixe em branco para manter.`
                : 'Events Manager → Configurações → Gerar token de acesso.'
            }
          >
            <Input
              type="password"
              value={draft.meta_capi_token}
              placeholder={instance.meta_capi_token__set ? '•••••••• (mantém o atual)' : ''}
              onChange={(e) => setDraft({ ...draft, meta_capi_token: e.target.value })}
            />
            {instance.meta_capi_token__set && <RevealSecret numberId={instance.id} field="meta_capi_token" />}
          </Field>
          <Field label="Test Event Code (opcional)" hint="Usado só nas regras marcadas como teste.">
            <Input
              value={draft.meta_test_event_code}
              placeholder="TEST12345"
              onChange={(e) => setDraft({ ...draft, meta_test_event_code: e.target.value })}
            />
          </Field>
        </div>

        <p className="text-xs text-ink-400">
          Identificação do anúncio — todos opcionais, basta um. O <code>ctwa_clid</code> é gerado pela conta que roda
          o anúncio: lead do Instagram vai com o ID do Instagram, o resto com o Page ID (se só um estiver preenchido,
          vai ele).
        </p>
        <div className="grid gap-4 md:grid-cols-3">
          <Field label="WABA ID (opcional)" hint="Business Manager → Configurações do negócio → Contas → Contas do WhatsApp → clique na conta: o número de identificação. Vai no evento padrão do WhatsApp.">
            <Input
              value={draft.meta_waba_id}
              placeholder="109876543210987"
              onChange={(e) => setDraft({ ...draft, meta_waba_id: e.target.value })}
            />
          </Field>
          <Field label="Page ID do Facebook (opcional)" hint="ID da Página do Facebook que roda o anúncio Click to WhatsApp. Preenchido, a conversão também sai no formato page_id + ctwa_clid, que não depende do WABA.">
            <Input
              value={draft.meta_page_id}
              placeholder="323681427480000"
              onChange={(e) => setDraft({ ...draft, meta_page_id: e.target.value })}
            />
          </Field>
          <Field label="ID do Instagram (opcional)" hint="ID da conta do Instagram que roda o anúncio (Business Manager → Contas → Contas do Instagram). Usado no lugar do Page ID quando o lead veio de anúncio no Instagram.">
            <Input
              value={draft.meta_instagram_id}
              placeholder="17841400000000000"
              onChange={(e) => setDraft({ ...draft, meta_instagram_id: e.target.value })}
            />
          </Field>
        </div>

        <Field
          label="Token de anúncios (ads_read) — opcional"
          hint={
            instance.meta_ads_token__set
              ? `Salvo (${instance.meta_ads_token__hint}). Deixe em branco para manter.`
              : 'É com ele que o ID do anúncio vira nome da campanha, conjunto e objetivo no CRM. Business Manager → Usuários do sistema → Gerar token com ads_read na conta de anúncios. Em branco, tenta o token da CAPI.'
          }
        >
          <Input
            type="password"
            value={draft.meta_ads_token}
            placeholder={instance.meta_ads_token__set ? '•••••••• (mantém o atual)' : ''}
            onChange={(e) => setDraft({ ...draft, meta_ads_token: e.target.value })}
          />
            {instance.meta_ads_token__set && <RevealSecret numberId={instance.id} field="meta_ads_token" />}
        </Field>

        <div className="space-y-3 rounded-xl border border-ink-800 bg-ink-950/40 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-xs font-medium text-ink-200">App da Meta do cliente (opcional)</p>
              <p className="text-[11px] leading-snug text-ink-500">
                O app que você criou na conta do cliente e que gerou o token do usuário do sistema. Com ele os envios
                levam o <code className="font-mono">appsecret_proof</code> (exigido quando o app tem “Exigir chave
                secreta do app” ligado) e dá para conferir tokens e Pixel aqui.
              </p>
            </div>
            {appSaved && <Badge tone="info">app salvo</Badge>}
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <Field label="App ID" hint="developers.facebook.com → seu app → Configurações do app → Básico → ID do app.">
              <Input
                value={draft.meta_app_id}
                inputMode="numeric"
                placeholder="1234567890123456"
                onChange={(e) => setDraft({ ...draft, meta_app_id: e.target.value.trim() })}
              />
            </Field>
            <Field
              label="Chave secreta do app"
              hint={
                instance.meta_app_secret__set
                  ? `Salva (${instance.meta_app_secret__hint}). Deixe em branco para manter.`
                  : 'Mesma tela → Chave secreta do app → Mostrar. Fica só no servidor, nunca volta para a tela.'
              }
            >
              <Input
                type="password"
                value={draft.meta_app_secret}
                placeholder={instance.meta_app_secret__set ? '•••••••• (mantém a atual)' : ''}
                onChange={(e) => setDraft({ ...draft, meta_app_secret: e.target.value })}
              />
            {instance.meta_app_secret__set && <RevealSecret numberId={instance.id} field="meta_app_secret" />}
            </Field>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button size="sm" disabled={checking || !appSaved} onClick={() => void runCheck()}>
              {checking ? 'conferindo…' : 'Verificar app, tokens e Pixel'}
            </Button>
            {!appSaved && <span className="text-[11px] text-ink-500">Salve o App ID e a chave para verificar.</span>}
          </div>
          {check && <MetaAppReport check={check} busy={checking} onExtend={() => void runCheck(true)} />}
        </div>

        {!hasBusinessId && (
          <Banner tone="warn">
            Sem WABA, Page ID nem ID do Instagram o Meta recusa o evento do WhatsApp (“não tem page_id nem
            whatsapp_business_account_id”, code 100 / subcode 2804116). Preencha ao menos um dos três.
          </Banner>
        )}

        {msg && <Banner tone={msg.tone}>{msg.text}</Banner>}

        <div className="flex items-center gap-3">
          <Button
            variant="primary"
            disabled={busy}
            onClick={async () => {
              setBusy(true)
              setMsg(null)
              try {
                await evolutionApi.patch(instance.id, draft)
                await onSaved()
                setMsg({ tone: 'good', text: 'Destino Meta salvo para esta linha. Faça o teste rápido de disparo logo abaixo.' })
                onConfigured?.()
              } catch (e) {
                setMsg({ tone: 'bad', text: (e as Error).message })
              } finally {
                setBusy(false)
              }
            }}
          >
            {busy ? 'salvando…' : 'Salvar'}
          </Button>
          <p className="text-[11px] leading-snug text-ink-500">
            O evento sai com <code className="font-mono">action_source=business_messaging</code> e o{' '}
            <code className="font-mono">ctwa_clid</code> do anúncio — é isso que faz o Meta atribuir a conversa à
            campanha.
          </p>
        </div>
      </div>
    </Card>
  )
}

const TOKEN_TYPE: Record<string, string> = {
  SYSTEM_USER: 'usuário do sistema',
  USER: 'token de pessoa',
  PAGE: 'token de Página',
  APP: 'token do app',
}

function Line({ ok, children }: { ok: boolean | null; children: React.ReactNode }) {
  const mark = ok === null ? '·' : ok ? '✓' : '✕'
  const color = ok === null ? 'text-ink-500' : ok ? 'text-wa-500' : 'text-red-400'
  return (
    <li className="flex gap-2 text-xs leading-relaxed">
      <span className={`w-3 shrink-0 font-semibold ${color}`}>{mark}</span>
      <span className="min-w-0 flex-1 text-ink-300">{children}</span>
    </li>
  )
}

/** Resultado do "Verificar app, tokens e Pixel". */
function MetaAppReport({ check, busy, onExtend }: { check: MetaAppCheck; busy: boolean; onExtend: () => void }) {
  const app = check.app
  const canExtend = check.tokens.some((t) => t.can_extend)
  return (
    <ul className="space-y-1.5 rounded-lg border border-ink-800 bg-ink-900/60 p-3">
      <Line ok={Boolean(app?.ok)}>
        {app?.ok ? (
          <>App <strong className="text-ink-100">{app.name || app.id}</strong> conferido (ID e chave batem).</>
        ) : (
          <>App ID ou chave secreta não conferem: {app?.error}</>
        )}
      </Line>
      {check.tokens.map((t) => {
        if (!t.set) return <Line key={t.field} ok={null}>{t.label}: não preenchido.</Line>
        if (t.error) return <Line key={t.field} ok={false}>{t.label}: {t.error}</Line>
        const expiry = t.expires_at
          ? `expira em ${new Date(t.expires_at).toLocaleDateString('pt-BR')}`
          : 'não expira'
        return (
          <Line key={t.field} ok={Boolean(t.ok)}>
            <strong className="text-ink-100">{t.label}</strong>
            {t.same_as_capi ? ' (o mesmo da CAPI)' : ''}: {TOKEN_TYPE[t.type ?? ''] ?? t.type ?? 'token'}, {expiry}
            {t.same_app === false && (
              <span className="text-amber-300">
                {' '}· é de outro app{t.application ? ` (${t.application})` : ''} — funciona, mas vai sem o appsecret_proof
              </span>
            )}
            {(t.problems ?? []).length > 0 && <span className="text-red-300"> · {(t.problems ?? []).join(' · ')}</span>}
            {(t.scopes ?? []).length > 0 && (
              <span className="block text-[11px] text-ink-500">permissões: {(t.scopes ?? []).join(', ')}</span>
            )}
          </Line>
        )
      })}
      {check.pixel ? (
        <Line ok={check.pixel.ok}>
          {check.pixel.ok ? (
            <>
              Token da CAPI alcança o Pixel <strong className="text-ink-100">{check.pixel.name || check.pixel.id}</strong>
              {check.pixel.last_fired_time
                ? ` · último evento em ${new Date(check.pixel.last_fired_time).toLocaleString('pt-BR')}`
                : ''}
            </>
          ) : (
            <>O token da CAPI não acessa o Pixel {check.pixel.id}: {check.pixel.error} — dê acesso ao conjunto de dados para o usuário do sistema no Business Manager.</>
          )}
        </Line>
      ) : (
        <Line ok={null}>Pixel: preencha o Pixel ID e o token da CAPI para conferir o acesso.</Line>
      )}
      {canExtend && (
        <li className="pt-1">
          <Button size="sm" variant="primary" disabled={busy} onClick={onExtend}>
            Trocar por token de 60 dias
          </Button>
          <span className="ml-2 text-[11px] text-ink-500">
            Token de pessoa vence em horas. O ideal é gerar o token no usuário do sistema, que não expira.
          </span>
        </li>
      )}
    </ul>
  )
}

/** Dispara um evento de TESTE (com o código de teste) para conferir o rastreamento do cliente. */
function QuickFireTest({ instance, catalog, nudge }: { instance: EvoInstance; catalog: RuleCatalog; nudge: number }) {
  const events = catalog.events.filter((e) => !e.name.startsWith('__'))
  const [event, setEvent] = useState('Lead')
  const [code, setCode] = useState(instance.meta_test_event_code ?? '')
  const [leads, setLeads] = useState<MetaTestLead[] | null>(null)
  const [leadId, setLeadId] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [res, setRes] = useState<MetaTestResult | null>(null)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    setRes(null)
    setErr(null)
    setLeadId(null)
    void evolutionApi.metaTestLeads(instance.id).then(setLeads).catch(() => setLeads([]))
  }, [instance.id])
  useEffect(() => setCode(instance.meta_test_event_code ?? ''), [instance.id, instance.meta_test_event_code])
  useEffect(() => {
    if (nudge > 0) ref.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [nudge])

  const ready = Boolean(instance.meta_dataset_id) && instance.meta_capi_token__set
  const fire = async () => {
    setBusy(true)
    setErr(null)
    setRes(null)
    try {
      setRes(await evolutionApi.metaTest(instance.id, { event_name: event, test_event_code: code.trim(), contact_id: leadId }))
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const who = (l: MetaTestLead) =>
    `${l.name || l.phone || `#${l.id}`}${l.source_app ? ` · ${l.source_app}` : ''}${l.created_at ? ` · ${new Date(l.created_at).toLocaleDateString('pt-BR')}` : ''}`

  return (
    <div ref={ref} className={nudge > 0 && !res ? 'rounded-2xl ring-2 ring-wa-500/60' : ''}>
      <Card
        title="Teste rápido de disparo"
        subtitle="Manda um evento de teste para o Pixel desta linha e mostra se o Meta aceitou — use sempre que cadastrar ou trocar os dados de um cliente."
        actions={res ? <Badge tone={res.ok ? 'good' : 'bad'}>{res.ok ? 'Meta aceitou' : 'Meta recusou'}</Badge> : undefined}
      >
        <div className="space-y-4">
          <div className="grid gap-3 md:grid-cols-3">
            <Field label="Evento">
              <EventPicker value={event} events={events} onChange={setEvent} />
            </Field>
            <Field
              label="Código de teste"
              hint="Gerenciador de Eventos → seu Pixel → Testar eventos → copie o código. Fica salvo na linha."
            >
              <Input value={code} placeholder="TEST12345" onChange={(e) => setCode(e.target.value)} />
            </Field>
            <Field label="Lead usado no teste" hint="O ctwa_clid do lead é o que o Meta confere no evento de WhatsApp.">
              <Select value={leadId ?? ''} onChange={(e) => setLeadId(e.target.value ? Number(e.target.value) : null)}>
                <option value="">
                  {leads === null ? 'carregando…' : leads.length ? 'O lead de anúncio mais recente' : 'Nenhum lead de anúncio ainda'}
                </option>
                {(leads ?? []).map((l) => (
                  <option key={l.id} value={l.id}>{who(l)}</option>
                ))}
              </Select>
            </Field>
          </div>

          {leads !== null && leads.length === 0 && (
            <Banner tone="warn">
              Esta linha ainda não recebeu lead de anúncio Click to WhatsApp. O teste sai sem o{' '}
              <code className="font-mono">ctwa_clid</code>: confere Pixel, token e WABA/Page ID, mas o Meta pode recusar
              por falta do clique. Para o teste completo, clique num anúncio do cliente e mande uma mensagem.
            </Banner>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <Button variant="primary" disabled={busy || !ready || !code.trim()} onClick={() => void fire()}>
              {busy ? 'disparando…' : '⚡ Disparar evento de teste'}
            </Button>
            <span className="text-[11px] leading-snug text-ink-500">
              {!ready
                ? 'Salve o Pixel e o token da CAPI acima primeiro.'
                : !code.trim()
                  ? 'Cole o código de teste para disparar.'
                  : 'Sai com o código de teste: aparece em “Testar eventos” e não conta para otimização nem relatório.'}
            </span>
          </div>

          {err && <Banner tone="bad">{err}</Banner>}

          {res && (
            <div className="space-y-2">
              <p className="text-xs text-ink-400">
                Evento <strong className="text-ink-200">{res.event_name}</strong> com o código{' '}
                <code className="font-mono">{res.test_code}</code>
                {res.lead ? <> · lead {who(res.lead)}</> : ' · sem lead de anúncio (sem ctwa_clid)'}
              </p>
              {res.results.map((r) => (
                <div key={r.format} className={`rounded-lg border px-3 py-2.5 text-xs ${
                  r.ok ? 'border-wa-500/30 bg-wa-900/20' : 'border-red-900/50 bg-red-950/30'}`}>
                  <p className={r.ok ? 'text-wa-500' : 'text-red-300'}>
                    <strong>{r.ok ? '✓' : '✕'} {r.label}</strong>
                    {r.ok ? ' — recebido pelo Meta.' : ` — ${r.error ?? 'recusado'}`}
                  </p>
                  {r.hint && <p className="mt-1 text-ink-300">👉 {r.hint}</p>}
                  <details className="mt-1.5">
                    <summary className="cursor-pointer text-[11px] text-ink-500">ver o que foi enviado e a resposta</summary>
                    <pre className="mt-1 max-h-60 overflow-auto rounded bg-ink-950 p-2 font-mono text-[10.5px] text-ink-300">
                      {JSON.stringify({ enviado: r.payload, resposta: r.response }, null, 2)}
                    </pre>
                  </details>
                </div>
              ))}
              {res.ok && (
                <p className="text-[11px] leading-snug text-ink-500">
                  Confira no Gerenciador de Eventos → Testar eventos: o evento aparece em alguns segundos. Está tudo
                  pronto para os disparos reais desta linha.
                </p>
              )}
            </div>
          )}
        </div>
      </Card>
    </div>
  )
}

/** Resultado ao vivo do simulador. */
function SimulationBanner({ result, text }: { result: SimulationResult | null; text: string }) {
  if (!text.trim()) {
    return (
      <p className="text-[11px] text-ink-500">
        Digite acima para ver, em tempo real, se essa regra dispararia o evento.
      </p>
    )
  }
  if (!result) return <p className="text-[11px] text-ink-500">testando…</p>

  if (!result.fires) {
    return (
      <div className="rounded-lg border border-red-900/50 bg-red-950/30 px-3 py-2 text-xs leading-relaxed text-red-300">
        <strong>Não dispararia.</strong> {result.reason}
      </div>
    )
  }
  return (
    <div className="rounded-lg border border-wa-500/30 bg-wa-900/30 px-3 py-2 text-xs leading-relaxed text-wa-500">
      {result.event_name === '__none__' ? (
        <strong>Casaria — o lead avança na etapa do funil, sem evento.</strong>
      ) : (
        <>
          <strong>Dispararia o evento {result.event_name}</strong>
          {result.value !== null ? ` com valor ${money(result.value, result.currency)}` : ' sem valor'}.
        </>
      )}{' '}
      {result.reason}{' '}
      {result.value_note}
    </div>
  )
}

function RuleEditor({
  rule,
  numberId,
  catalog,
  onChanged,
}: {
  rule: KeywordRule | null
  numberId: number
  catalog: RuleCatalog
  onChanged: () => Promise<void>
}) {
  const initial = useMemo(() => (rule ? toDraft(rule) : NEW_RULE), [rule])
  const [draft, setDraft] = useState<Draft>(initial)
  const [sample, setSample] = useState('')
  const [result, setResult] = useState<SimulationResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const timer = useRef<number | undefined>(undefined)

  useEffect(() => setDraft(initial), [initial])

  // nomes das etapas como estão no funil desta linha ("Orçamento enviado"…) e os
  // eventos personalizados da linha no topo da lista
  const lineFunnel = useFunnelConfig(numberId)
  const lineEvents = useLineCustomEvents(numberId)
  const events = useMemo(
    () => [
      ...lineEvents.map((e) => ({
        name: e.name,
        label: `★ ${e.label ? `${e.label} — ${e.name}` : e.name}`,
        accepts_value: true,
      })),
      ...catalog.events.filter((c) => !lineEvents.some((e) => e.name === c.name)),
    ],
    [catalog.events, lineEvents],
  )

  const dirty = JSON.stringify(draft) !== JSON.stringify(initial)
  const eventInfo = events.find((e) => e.name === draft.event_name)
  const isCustomEvent = !eventInfo
  const eventError = isCustomEvent ? customEventError(draft.event_name) : null

  // simulação com debounce: o veredito vem do backend, a mesma função que o
  // webhook usa — o simulador não pode "achar" diferente do disparo real.
  const simulate = useCallback(
    (text: string, current: Draft) => {
      window.clearTimeout(timer.current)
      if (!text.trim()) {
        setResult(null)
        return
      }
      timer.current = window.setTimeout(() => {
        void rulesApi
          .simulate({
            text,
            keyword: current.keyword,
            match_mode: current.match_mode,
            rule_direction: current.direction,
            value_mode: current.value_mode,
            value_fixed: current.value_fixed,
            currency: current.currency,
            event_name: current.event_name,
            active: current.active,
          })
          .then(setResult)
          .catch(() => setResult(null))
      }, 250)
    },
    [],
  )

  useEffect(() => {
    simulate(sample, draft)
    return () => window.clearTimeout(timer.current)
  }, [sample, draft, simulate])

  const patch = (change: Partial<Draft>) => setDraft({ ...draft, ...change })

  const save = async () => {
    setBusy(true)
    setErr(null)
    try {
      const payload = { ...draft, keyword: draft.keyword.trim() }
      if (rule) await rulesApi.patch(rule.id, payload)
      else await rulesApi.create({ ...payload, wa_number_id: numberId })
      await onChanged()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!rule) {
      await onChanged()
      return
    }
    if (!window.confirm(`Remover a regra “${rule.keyword}”?`)) return
    setBusy(true)
    try {
      await rulesApi.remove(rule.id)
      await onChanged()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4 rounded-xl border border-ink-800 bg-ink-950/60 p-4">
      <div className="flex items-end gap-3">
        <div className="flex-1">
          <Field label="Evento">
            <EventPicker
              value={draft.event_name}
              events={events}
              optionSuffix={(name) => (events.find((e) => e.name === name)?.accepts_value ? ' (aceita valor)' : '')}
              onChange={(name) => patch({ event_name: name })}
            />
          </Field>
        </div>
        <TrashButton onClick={() => void remove()} title="remover regra" />
      </div>

      <Field
        label="Mover o lead no funil para"
        hint="Quando a palavra-chave aparecer, o lead avança para essa etapa (nunca volta). Ex.: “agendamento confirmado” → Agendamento confirmado."
      >
        <Select value={draft.set_stage ?? ''} onChange={(e) => patch({ set_stage: e.target.value || null })}>
          <option value="">Não mexer na etapa</option>
          {(catalog.stages ?? [])
            .filter((s) => !lineFunnel.funnel.hidden.includes(s.value as CrmStage) || s.value === draft.set_stage)
            .map((s) => (
              <option key={s.value} value={s.value}>
                {lineFunnel.label(s.value as CrmStage) || s.label}
              </option>
            ))}
        </Select>
      </Field>

      <Field label="Palavra-chave" hint="O termo que aparece na mensagem para o evento disparar.">
        <Input
          value={draft.keyword}
          placeholder="Agradecemos a confiança"
          onChange={(e) => patch({ keyword: e.target.value })}
        />
      </Field>

      <RadioGroup
        name={`match-${rule?.id ?? 'novo'}`}
        value={draft.match_mode}
        options={catalog.match_modes}
        onChange={(v) => patch({ match_mode: v as Draft['match_mode'] })}
      />

      <div className="space-y-2 border-t border-ink-800 pt-3">
        <span className="block text-xs font-medium text-ink-300">
          Valor {isCustomEvent || eventInfo?.accepts_value ? '(opcional)' : '(o evento escolhido normalmente não usa valor)'}
        </span>
        <RadioGroup
          name={`value-${rule?.id ?? 'novo'}`}
          value={draft.value_mode}
          options={catalog.value_modes}
          onChange={(v) => patch({ value_mode: v as Draft['value_mode'] })}
        />
        {draft.value_mode === 'fixed' && (
          <div className="grid max-w-xs gap-3 pt-1">
            <Field label="Valor fixo">
              <Input
                type="number"
                step="0.01"
                value={draft.value_fixed ?? ''}
                placeholder="250.00"
                onChange={(e) => patch({ value_fixed: e.target.value === '' ? null : Number(e.target.value) })}
              />
            </Field>
          </div>
        )}
      </div>

      <div className="space-y-3 border-t border-ink-800 pt-3">
        <div className="flex items-center gap-1.5">
          <span className="text-xs font-medium text-ink-300">🧪 Simular mensagem enviada</span>
          <Info text="Roda a mesma verificação do rastreio real, sem enviar nada e sem gravar lead." />
        </div>
        <p className="text-[11px] text-ink-500">
          Simule o que {catalog.directions.find((d) => d.value === draft.direction)?.label.toLowerCase() ?? 'o atendente'}{' '}
          enviaria no chat.
        </p>
        <Textarea
          rows={3}
          value={sample}
          placeholder="Digite ou cole uma mensagem para testar se esta regra dispararia o evento…"
          onChange={(e) => setSample(e.target.value)}
        />
        <SimulationBanner result={result} text={sample} />
      </div>

      <details className="rounded-lg border border-ink-800 bg-ink-850">
        <summary className="cursor-pointer px-3 py-2 text-xs text-ink-300">Opções avançadas</summary>
        <div className="space-y-3 px-3 pb-3 pt-1">
          <Field label="Quem precisa escrever a palavra-chave">
            <Select value={draft.direction} onChange={(e) => patch({ direction: e.target.value as Draft['direction'] })}>
              {catalog.directions.map((d) => (
                <option key={d.value} value={d.value}>
                  {d.label}
                </option>
              ))}
            </Select>
          </Field>
          <Toggle
            checked={draft.require_attribution}
            onChange={(v) => patch({ require_attribution: v })}
            label="Só disparar para lead vindo de anúncio (com ctwa_clid)"
          />
          <Toggle
            checked={draft.once_per_contact}
            onChange={(v) => patch({ once_per_contact: v })}
            label="No máximo um disparo por lead"
          />
          <Toggle
            checked={draft.is_test}
            onChange={(v) => patch({ is_test: v })}
            label="Modo teste (usa o Test Event Code — aparece em Test Events e não afeta otimização)"
          />
          <Toggle checked={draft.active} onChange={(v) => patch({ active: v })} label="Regra ativa" />
        </div>
      </details>

      {err && <Banner tone="bad">{err}</Banner>}

      <div className="flex flex-wrap items-center gap-3">
        <Button variant="primary" size="sm" disabled={busy || !dirty || !draft.keyword.trim() || eventError !== null}
          onClick={save}
        >
          {busy ? 'salvando…' : rule ? 'Salvar regra' : 'Criar regra'}
        </Button>
        {dirty && <Badge tone="warn">alterações não salvas</Badge>}
        {rule && (
          <span className="text-[11px] text-ink-500">
            {rule.hits} disparo(s)
            {rule.last_fired_at ? ` · último em ${when(rule.last_fired_at)}` : ''}
          </span>
        )}
        {rule && !rule.active && <Badge tone="warn">inativa</Badge>}
      </div>
    </div>
  )
}

/** Objetivo da campanha → evento que o disparo "pelo objetivo" manda nesta linha. */
function ObjectiveEvents({
  instance,
  catalog,
  onSaved,
}: {
  instance: EvoInstance
  catalog: RuleCatalog
  onSaved: () => Promise<void>
}) {
  const [overview, setOverview] = useState<CampaignOverview | null>(null)
  const [draft, setDraft] = useState<Record<string, string>>(instance.objective_events ?? {})
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'good' | 'bad'; text: string } | null>(null)
  const events = catalog.events.filter((e) => e.name !== '__objective__' && e.name !== '__none__')

  useEffect(() => {
    setDraft(instance.objective_events ?? {})
    void crmApi
      .campaigns(instance.id)
      .then(setOverview)
      .catch(() => setOverview(null))
  }, [instance.id, instance.objective_events])

  if (!overview) return null
  const dirty = JSON.stringify(draft) !== JSON.stringify(instance.objective_events ?? {})
  const invalid = Object.values(draft).some(
    (name) => !events.some((e) => e.name === name) && customEventError(name) !== null,
  )

  return (
    <Card
      title="Evento pelo objetivo da campanha"
      subtitle="Qual evento sai quando o disparo (no CRM ou numa regra) é “pelo objetivo da campanha”."
      actions={
        overview.has_ads_token ? (
          <Badge tone="good">token de anúncios ok</Badge>
        ) : (
          <Badge tone="warn">sem token de anúncios</Badge>
        )
      }
    >
      <div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {overview.objectives.map((o) => (
            <Field key={o.value} label={o.label}>
              <EventPicker
                value={draft[o.value] ?? ''}
                events={events}
                emptyLabel={`padrão (${o.default_event})`}
                onChange={(name) => {
                  const next = { ...draft }
                  if (name) next[o.value] = name
                  else delete next[o.value]
                  setDraft(next)
                }}
              />
            </Field>
          ))}
        </div>
        <p className="max-w-3xl text-[11px] leading-relaxed text-ink-500">
          O objetivo vem da Marketing API pelo ID do anúncio do lead (<code className="font-mono">sourceId</code> do
          Click to WhatsApp). Lead sem campanha conhecida usa o evento padrão da linha. Nas regras de palavra-chave,
          escolha o evento <em>“Pelo objetivo da campanha”</em> para a mesma frase do atendente disparar{' '}
          <code className="font-mono">Lead</code> numa campanha de Cadastros e <code className="font-mono">Purchase</code>{' '}
          numa de Vendas. Para mandar um nome seu (ex.: <code className="font-mono">AgendamentoConfirmado</code>), escolha{' '}
          <em>“Evento personalizado…”</em>.
        </p>
        {msg && <Banner tone={msg.tone}>{msg.text}</Banner>}
        <Button
          variant="primary"
          disabled={busy || !dirty || invalid}
          onClick={async () => {
            setBusy(true)
            setMsg(null)
            try {
              await evolutionApi.patch(instance.id, { objective_events: draft })
              await onSaved()
              setMsg({ tone: 'good', text: 'Mapa de objetivo → evento salvo para esta linha.' })
            } catch (e) {
              setMsg({ tone: 'bad', text: (e as Error).message })
            } finally {
              setBusy(false)
            }
          }}
        >
          {busy ? 'salvando…' : 'Salvar'}
        </Button>
      </div>
    </Card>
  )
}

/** Eventos personalizados da linha: aparecem no topo do “Escolher evento” do CRM. */
function LineCustomEvents({ numberId }: { numberId: number }) {
  const [saved, setSaved] = useState<LineCustomEvent[] | null>(null)
  const [rows, setRows] = useState<{ name: string; label: string; value: string }[]>([])
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'good' | 'bad'; text: string } | null>(null)

  const toRows = (evs: LineCustomEvent[]) =>
    evs.map((e) => ({ name: e.name, label: e.label, value: e.value != null ? String(e.value) : '' }))

  useEffect(() => {
    setSaved(null)
    setMsg(null)
    crmApi
      .customEvents(numberId)
      .then((r) => {
        setSaved(r.events)
        setRows(toRows(r.events))
      })
      .catch((e: Error) => setMsg({ tone: 'bad', text: e.message }))
  }, [numberId])

  if (saved === null) return null
  const dirty = JSON.stringify(rows) !== JSON.stringify(toRows(saved))
  const errors = rows.map((r) => customEventError(r.name))
  const invalid = errors.some(Boolean) || new Set(rows.map((r) => r.name)).size !== rows.length
  const set = (i: number, patch: Partial<(typeof rows)[number]>) =>
    setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)))

  return (
    <Card
      title="Eventos personalizados da linha"
      subtitle="Os eventos que este cliente usa no dia a dia. Aparecem primeiro (★) no “Escolher evento” do CRM."
    >
      <div className="space-y-3">
        {rows.length === 0 && (
          <p className="text-xs text-ink-500">
            Nenhum ainda. Ex.: <code className="font-mono">OrcamentoEnviado</code>,{' '}
            <code className="font-mono">AgendamentoConfirmado</code>, <code className="font-mono">PacienteCompareceu</code>.
          </p>
        )}
        {rows.map((r, i) => (
          <div key={i} className="grid gap-2 sm:grid-cols-[1.2fr_1.2fr_0.7fr_auto] sm:items-start">
            <div>
              <Input
                value={r.name}
                placeholder="NomeDoEvento"
                maxLength={50}
                onChange={(e) => set(i, { name: e.target.value.replace(/\s+/g, '') })}
              />
              {r.name && errors[i] && <p className="mt-1 text-[11px] text-red-300">{errors[i]}</p>}
            </div>
            <Input value={r.label} placeholder="Nome na tela (opcional)" maxLength={80}
              onChange={(e) => set(i, { label: e.target.value })} />
            <Input type="number" min={0} value={r.value} placeholder="Valor padrão"
              onChange={(e) => set(i, { value: e.target.value })} />
            <Button size="sm" onClick={() => setRows(rows.filter((_, j) => j !== i))}>
              remover
            </Button>
          </div>
        ))}
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" disabled={rows.length >= 20} onClick={() => setRows([...rows, { name: '', label: '', value: '' }])}>
            + adicionar evento
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={busy || !dirty || invalid}
            onClick={async () => {
              setBusy(true)
              setMsg(null)
              try {
                const r = await crmApi.saveCustomEvents(
                  numberId,
                  rows.map((x) => ({ name: x.name.trim(), label: x.label.trim(), value: x.value === '' ? null : Number(x.value) })),
                )
                forgetLineCustomEvents(numberId)
                setSaved(r.events)
                setRows(toRows(r.events))
                setMsg({ tone: 'good', text: 'Eventos salvos. Já aparecem no CRM desta linha.' })
              } catch (e) {
                setMsg({ tone: 'bad', text: (e as Error).message })
              } finally {
                setBusy(false)
              }
            }}
          >
            {busy ? 'salvando…' : 'Salvar eventos'}
          </Button>
        </div>
        <p className="max-w-3xl text-[11px] leading-relaxed text-ink-500">
          Saem pela API de Conversões com esse nome e o <code className="font-mono">ctwa_clid</code> do anúncio. No
          Gerenciador de Eventos, crie uma conversão personalizada com o mesmo nome para usar nas campanhas. O valor
          padrão já vem preenchido no disparo (dá para mudar na hora).
        </p>
        {msg && <Banner tone={msg.tone}>{msg.text}</Banner>}
      </div>
    </Card>
  )
}

/** Mensagens de uma sequência de follow-up (até 5), cada uma X horas/dias depois da anterior. */
function FollowupStepsEditor({
  steps,
  firstLabel,
  onChange,
}: {
  steps: FollowupStep[]
  firstLabel: string
  onChange: (steps: FollowupStep[]) => void
}) {
  const setStep = (i: number, patch: Partial<FollowupStep>) =>
    onChange(steps.map((s, j) => (j === i ? { ...s, ...patch } : s)))
  return (
    <div className="space-y-2">
      {steps.map((step, i) => (
        <div key={i} className="space-y-2 rounded-xl border border-ink-800 bg-ink-950/60 p-3">
          <div className="flex flex-wrap items-center gap-2 text-xs text-ink-300">
            <span className="font-semibold text-ink-100">{i + 1}ª mensagem</span>
            <span>—</span>
            <div className="w-20">
              <Input type="number" min={1} value={String(step.delay)} onChange={(e) => setStep(i, { delay: Number(e.target.value) })} />
            </div>
            <div className="w-28">
              <Select value={step.unit} onChange={(e) => setStep(i, { unit: e.target.value as FollowupStep['unit'] })}>
                <option value="hours">hora(s)</option>
                <option value="days">dia(s)</option>
              </Select>
            </div>
            <span>{i === 0 ? firstLabel : 'depois da anterior'}</span>
            <span className="flex-1" />
            <TrashButton onClick={() => onChange(steps.filter((_, j) => j !== i))} />
          </div>
          <Textarea rows={2} value={step.text} maxLength={1000} onChange={(e) => setStep(i, { text: e.target.value })} />
        </div>
      ))}
      <Button size="sm" disabled={steps.length >= 5} onClick={() => onChange([...steps, { delay: 3, unit: 'days', text: '' }])}>
        + adicionar mensagem
      </Button>
    </div>
  )
}

function CheckLine({ checked, onChange, label, hint }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string }) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5">
      <input
        type="checkbox"
        className="mt-0.5 size-4 shrink-0 accent-wa-500"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>
        <span className="block text-sm text-ink-200">{label}</span>
        {hint && <span className="block text-[11px] text-ink-500">{hint}</span>}
      </span>
    </label>
  )
}

const SILENCE_STAGES: CrmStage[] = ['novo', 'mql', 'conversando', 'agendado', 'compareceu']

/** Follow-up da linha: retorno combinado ("me chama depois") e follow-up de quem parou de responder. */
function FollowupSettings({ numberId }: { numberId: number }) {
  const [saved, setSaved] = useState<FollowupConfig | null>(null)
  const [draft, setDraft] = useState<FollowupConfig | null>(null)
  const [keywords, setKeywords] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'good' | 'bad'; text: string } | null>(null)
  const funnel = useFunnelConfig(numberId)
  const followLabel = funnel.label('followup')

  useEffect(() => {
    setSaved(null)
    setMsg(null)
    crmApi
      .followupConfig(numberId)
      .then((c) => {
        setSaved(c)
        setDraft(c)
        setKeywords(c.retorno.keywords.join('\n'))
      })
      .catch((e: Error) => setMsg({ tone: 'bad', text: e.message }))
  }, [numberId])

  if (!saved || !draft) return msg ? <Banner tone={msg.tone}>{msg.text}</Banner> : null
  const body: FollowupConfig = {
    ...draft,
    retorno: {
      ...draft.retorno,
      keywords: keywords
        .split('\n')
        .map((k) => k.trim())
        .filter(Boolean),
    },
  }
  const strip = (c: FollowupConfig) => ({ ...c, channel: undefined })
  const dirty = JSON.stringify(strip(body)) !== JSON.stringify(strip(saved))
  const ret = draft.retorno
  const sil = draft.sem_resposta
  const setRet = (patch: Partial<FollowupConfig['retorno']>) => setDraft({ ...draft, retorno: { ...ret, ...patch } })
  const setSil = (patch: Partial<FollowupConfig['sem_resposta']>) =>
    setDraft({ ...draft, sem_resposta: { ...sil, ...patch } })
  const section = 'space-y-4 rounded-2xl border border-ink-800 p-4'

  return (
    <Card
      title="Follow-up e retorno"
      subtitle="Mensagens que saem sozinhas pelo WhatsApp da linha. Movimentam o kanban, mas não disparam evento de conversão."
    >
      <div className="space-y-4">
        {saved.channel === 'cloud' && (
          <Banner tone="warn">
            Linha da Cloud API: a Meta recusa texto livre fora da janela de 24h, então nada disso envia por aqui. Use em
            linhas da Evolution.
          </Banner>
        )}

        {/* 1. retorno combinado */}
        <div className={section}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <p className="text-sm font-semibold text-ink-100">Retorno combinado</p>
              <p className="text-[12px] text-ink-400">
                O cliente pede para chamar depois (“me chama semana que vem”) e a linha retorna sozinha no prazo. Também dá
                para agendar com data e hora no painel do lead.
              </p>
            </div>
            <Toggle checked={ret.enabled} onChange={(v) => setRet({ enabled: v })} label="Ligado" />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Field
              label="Frases que pedem o retorno (uma por linha)"
              hint="A frase inteira precisa aparecer na mensagem; acento, maiúscula e pontuação não importam."
            >
              <Textarea rows={6} value={keywords} onChange={(e) => setKeywords(e.target.value)} />
            </Field>
            <div className="space-y-3">
              <Field label="Quem escreve a frase">
                <Select
                  value={ret.direction}
                  onChange={(e) => setRet({ direction: e.target.value as FollowupConfig['retorno']['direction'] })}
                >
                  <option value="customer">O cliente (“me chama semana que vem”)</option>
                  <option value="attendant">O atendente (“combinado, te chamo na segunda”)</option>
                  <option value="any">Qualquer um dos dois</option>
                </Select>
              </Field>
              <CheckLine
                checked={ret.move_stage}
                onChange={(v) => setRet({ move_stage: v })}
                label={`Mover o lead para “${followLabel}”`}
              />
              <p className="text-[11px] leading-relaxed text-ink-500">
                Para sozinho se o cliente voltar a falar (a resposta logo em seguida ao pedido, tipo “ok, obrigado”, não
                conta) ou se o lead mudar de etapa.
              </p>
            </div>
          </div>
          <FollowupStepsEditor steps={ret.steps} firstLabel="depois do pedido" onChange={(steps) => setRet({ steps })} />
        </div>

        {/* 2. quem parou de responder */}
        <div className={section}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <p className="text-sm font-semibold text-ink-100">Follow-up de quem parou de responder</p>
              <p className="text-[12px] text-ink-400">
                O atendente falou por último e o cliente sumiu: passado o prazo da 1ª mensagem, a sequência começa sozinha.
                Vale só para conversas depois de ligar — o histórico antigo fica de fora.
              </p>
            </div>
            <Toggle checked={sil.enabled} onChange={(v) => setSil({ enabled: v })} label="Ligado" />
          </div>
          <div className="space-y-2">
            <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-500">Em quais etapas</p>
            <div className="flex flex-wrap gap-x-5 gap-y-2">
              {SILENCE_STAGES.filter((st) => funnel.stages.includes(st) || sil.stages.includes(st)).map((st) => (
                <CheckLine
                  key={st}
                  checked={sil.stages.includes(st)}
                  label={funnel.label(st)}
                  onChange={(v) =>
                    setSil({ stages: v ? [...sil.stages, st] : sil.stages.filter((x) => x !== st) })
                  }
                />
              ))}
            </div>
          </div>
          <CheckLine
            checked={sil.move_stage}
            onChange={(v) => setSil({ move_stage: v })}
            label={`Mover o lead para “${followLabel}” quando começar`}
            hint="Desmarcado, o lead fica na etapa em que está (ex.: continua em orçamento enviado)."
          />
          <FollowupStepsEditor
            steps={sil.steps}
            firstLabel="sem resposta, depois da última mensagem do atendente"
            onChange={(steps) => setSil({ steps })}
          />
          <p className="text-[11px] leading-relaxed text-ink-500">
            Para sozinho quando o cliente responde ou o lead muda de etapa. Uma sequência por silêncio: se o cliente não
            voltar a falar, não começa outra.
          </p>
        </div>

        {/* janela de envio, vale para os dois */}
        <div className="flex flex-wrap items-end gap-4">
          <div className="w-32">
            <Field label="Enviar a partir de">
              <Input type="time" value={draft.window_start} onChange={(e) => setDraft({ ...draft, window_start: e.target.value })} />
            </Field>
          </div>
          <div className="w-32">
            <Field label="até">
              <Input type="time" value={draft.window_end} onChange={(e) => setDraft({ ...draft, window_end: e.target.value })} />
            </Field>
          </div>
          <div className="pb-2">
            <Toggle
              checked={draft.weekdays_only}
              onChange={(v) => setDraft({ ...draft, weekdays_only: v })}
              label="Só em dias úteis (seg a sex)"
            />
          </div>
        </div>
        <p className="max-w-3xl text-[11px] leading-relaxed text-ink-500">
          Use <code className="font-mono">{'{nome}'}</code> para o primeiro nome do lead. Mensagem que vencer fora do horário
          sai no próximo horário permitido. No painel do lead dá para agendar retorno, iniciar o follow-up ou cancelar.
        </p>
        {msg && <Banner tone={msg.tone}>{msg.text}</Banner>}
        <Button
          size="sm"
          variant="primary"
          disabled={busy || !dirty}
          onClick={async () => {
            setBusy(true)
            setMsg(null)
            try {
              const c = await crmApi.saveFollowupConfig(numberId, body)
              setSaved(c)
              setDraft(c)
              setKeywords(c.retorno.keywords.join('\n'))
              setMsg({ tone: 'good', text: 'Follow-up salvo.' })
            } catch (e) {
              setMsg({ tone: 'bad', text: (e as Error).message })
            } finally {
              setBusy(false)
            }
          }}
        >
          {busy ? 'salvando…' : 'Salvar follow-up'}
        </Button>
      </div>
    </Card>
  )
}

/** O que sai sozinho quando o atendente move o lead para o fechamento. */
function CloseEvents({ numberId }: { numberId: number }) {
  const [saved, setSaved] = useState<CloseEventsConfig | null>(null)
  const [draft, setDraft] = useState<CloseEventsConfig | null>(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'good' | 'bad'; text: string } | null>(null)
  // nome da etapa de orçamento/proposta no funil desta linha
  const [quoteLabel, setQuoteLabel] = useState('Agendado')

  useEffect(() => {
    crmApi
      .funnel(numberId)
      .then((f) => setQuoteLabel(f.labels.agendado || 'Agendado'))
      .catch(() => setQuoteLabel('Agendado'))
  }, [numberId])

  useEffect(() => {
    setSaved(null)
    setMsg(null)
    crmApi
      .closeEvents(numberId)
      .then((c) => {
        setSaved(c)
        setDraft(c)
      })
      .catch((e: Error) => setMsg({ tone: 'bad', text: e.message }))
  }, [numberId])

  if (!saved || !draft) return msg ? <Banner tone={msg.tone}>{msg.text}</Banner> : null
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved)
  const usesMql = draft.mql || draft.mql_on_quote
  const nameError = usesMql ? customEventError(draft.mql_event) : null

  return (
    <Card
      title="Eventos automáticos do funil"
      subtitle="O que sai sozinho quando você move o lead à mão no kanban: no fechamento (Serviço fechado, Venda fechada…) e, se quiser, no orçamento."
    >
      <div className="space-y-3">
        <Toggle
          checked={draft.purchase}
          onChange={(v) => setDraft({ ...draft, purchase: v })}
          label="Disparar Purchase com o valor da venda informado"
        />
        <div className="space-y-1.5">
          <Toggle
            checked={draft.mql}
            onChange={(v) => setDraft({ ...draft, mql: v })}
            label="Disparar o evento de MQL"
          />
          <label className="flex cursor-pointer items-start gap-2.5 pl-1">
            <input
              type="checkbox"
              className="mt-0.5 size-4 shrink-0 accent-wa-500"
              checked={draft.mql_on_quote}
              onChange={(e) => setDraft({ ...draft, mql_on_quote: e.target.checked })}
            />
            <span>
              <span className="block text-sm text-ink-200">
                Disparar o MQL também ao mover para “{quoteLabel}”
              </span>
              <span className="block text-[11px] text-ink-500">
                Quem recebe o MQL aqui não recebe de novo no fechamento — lá sai só o Purchase.
              </span>
            </span>
          </label>
          {usesMql && (
            <div className="max-w-xs">
              <Input
                value={draft.mql_event}
                maxLength={50}
                onChange={(e) => setDraft({ ...draft, mql_event: e.target.value.replace(/\s+/g, '') })}
              />
              {nameError && <p className="mt-1 text-[11px] text-red-300">{nameError}</p>}
            </div>
          )}
        </div>
        <p className="max-w-3xl text-[11px] leading-relaxed text-ink-500">
          Saem de verdade (não como teste), uma vez por lead: ir e voltar de etapa não manda outra venda, e o MQL não
          sai de novo para quem já tem. Purchase só sai com valor. Editar o valor depois não dispara de novo.
        </p>
        <Button
          size="sm"
          variant="primary"
          disabled={busy || !dirty || Boolean(nameError)}
          onClick={async () => {
            setBusy(true)
            setMsg(null)
            try {
              const c = await crmApi.saveCloseEvents(numberId, draft)
              setSaved(c)
              setDraft(c)
              setMsg({ tone: 'good', text: 'Salvo.' })
            } catch (e) {
              setMsg({ tone: 'bad', text: (e as Error).message })
            } finally {
              setBusy(false)
            }
          }}
        >
          {busy ? 'salvando…' : 'Salvar'}
        </Button>
        {msg && <Banner tone={msg.tone}>{msg.text}</Banner>}
      </div>
    </Card>
  )
}

export default function Tracking({ onChanged }: { onChanged: () => void }) {
  const { numberId, current, numbers, reload, loading } = useNumber()
  const [catalog, setCatalog] = useState<RuleCatalog | null>(null)
  const [rules, setRules] = useState<KeywordRule[]>([])
  const [adding, setAdding] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [testNudge, setTestNudge] = useState(0)

  useEffect(() => setTestNudge(0), [numberId])

  useEffect(() => {
    void rulesApi.catalog().then(setCatalog).catch((e) => setErr((e as Error).message))
  }, [])

  const loadRules = useCallback(async () => {
    if (numberId === undefined) {
      setRules([])
      return
    }
    setRules(await rulesApi.list(numberId))
  }, [numberId])

  useEffect(() => {
    void loadRules().catch((e) => setErr((e as Error).message))
  }, [loadRules])

  const refresh = async () => {
    await loadRules()
    await reload()
    onChanged()
  }

  if (loading || !catalog) return <p className="text-sm text-ink-500">carregando…</p>

  if (numbers.length === 0) {
    return (
      <Empty>
        Nenhuma linha cadastrada. Comece na aba <strong className="text-ink-300">Conexão</strong>: uma instância da
        Evolution API ou uma linha da Cloud API oficial.
      </Empty>
    )
  }

  if (numberId === undefined || !current) {
    return <Empty>Escolha uma linha no topo da tela — Pixel, token e palavras-chave são de cada linha.</Empty>
  }

  return (
    <div className="space-y-5">
      {err && <Banner tone="bad">{err}</Banner>}

      <MetaConnect instance={current} onSaved={refresh} />

      <MetaDestination instance={current} onSaved={refresh} onConfigured={() => setTestNudge((n) => n + 1)} />

      <QuickFireTest instance={current} catalog={catalog} nudge={testNudge} />

      <LineCustomEvents numberId={current.id} />

      <CloseEvents numberId={current.id} />

      <FollowupSettings numberId={current.id} />

      <ObjectiveEvents instance={current} catalog={catalog} onSaved={refresh} />

      <Card
        title="Eventos de conversão por palavra-chave"
        subtitle="Dispare eventos automaticamente quando a mensagem contiver o termo configurado."
        actions={
          <Button size="sm" variant="primary" onClick={() => setAdding(true)} disabled={adding}>
            Adicionar regra
          </Button>
        }
      >
        <div className="space-y-4">
          <p className="max-w-3xl text-xs leading-relaxed text-ink-500">
            Crie regras para disparar eventos quando o atendente responder com termos específicos. Por padrão o
            evento sai quando <strong className="text-ink-300">o atendente</strong> envia uma mensagem contendo a
            palavra-chave — é o momento em que a conversa virou atendimento de verdade, e não quando a pessoa só
            disse “oi”. Além dos eventos padrão, dá para mandar um <strong className="text-ink-300">evento
            personalizado</strong> com o nome que você quiser — ele sai atribuído ao anúncio de WhatsApp do mesmo jeito.
            Use o simulador de cada regra para conferir antes de valer no chat.
          </p>

          {rules.length === 0 && !adding && (
            <Empty>
              Nenhuma regra nesta linha. Clique em “Adicionar regra” e configure a palavra-chave que o atendente
              usa quando fecha o atendimento.
            </Empty>
          )}

          {rules.map((rule) => (
            <RuleEditor
              key={rule.id}
              rule={rule}
              numberId={numberId}
              catalog={catalog}
              onChanged={refresh}
            />
          ))}

          {adding && (
            <RuleEditor
              rule={null}
              numberId={numberId}
              catalog={catalog}
              onChanged={async () => {
                setAdding(false)
                await refresh()
              }}
            />
          )}
        </div>
      </Card>
    </div>
  )
}
