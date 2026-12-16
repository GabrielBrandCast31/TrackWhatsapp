/** Funil do kanban de cada cliente (linha).
 *
 *  As 7 etapas por dentro são sempre as mesmas — marcos, regras de palavra-chave,
 *  IA e relatórios dependem delas. Cada linha escolhe uma predefinição (ou
 *  personaliza): o nome que cada etapa mostra e quais etapas do meio ficam
 *  escondidas no kanban. Fica salvo na linha, no servidor.
 */
import { createContext, useCallback, useContext, useEffect, useState } from 'react'

import { crmApi, CRM_STAGES, CRM_STAGE_LABEL, type CrmFunnel, type CrmFunnelPreset, type CrmStage } from './api'
import { Banner, Button, Input } from './ui'

const HIDEABLE: CrmStage[] = ['mql', 'conversando', 'agendado', 'compareceu', 'followup']
export const CUSTOM = 'personalizado'

const DEFAULT_FUNNEL: CrmFunnel = {
  preset: 'clinica',
  labels: { ...CRM_STAGE_LABEL },
  hidden: [],
}

type FunnelCtx = {
  numberId?: number
  funnel: CrmFunnel
  presets: CrmFunnelPreset[]
  /** nome da etapa no funil desta linha */
  label: (s: CrmStage) => string
  /** etapas que aparecem (na ordem), sem as escondidas */
  stages: CrmStage[]
  save: (body: { preset: string; labels?: Partial<Record<CrmStage, string>>; hidden?: CrmStage[] }) => Promise<void>
}

function build(
  numberId: number | undefined,
  funnel: CrmFunnel,
  presets: CrmFunnelPreset[],
  save: FunnelCtx['save'],
): FunnelCtx {
  return {
    numberId,
    funnel,
    presets,
    label: (s) => funnel.labels[s] ?? CRM_STAGE_LABEL[s],
    stages: CRM_STAGES.filter((s) => !funnel.hidden.includes(s)),
    save,
  }
}

const Ctx = createContext<FunnelCtx>(build(undefined, DEFAULT_FUNNEL, [], async () => {}))

/** Etapa em que se registra o valor do orçamento/proposta: a "agendado" quando o
 *  funil da linha a chama de “Orçamento…” ou “Proposta…”. */
export function isQuoteStage(stage: CrmStage, label: string): boolean {
  return stage === 'agendado' && /or[çc]amento|proposta/i.test(label)
}

/** Lê um valor em reais digitado à mão ("1.234,56", "R$ 900"). null = cancelou; undefined = em branco/inválido. */
export function askMoney(question: string): number | null | undefined {
  const raw = window.prompt(question, '')
  if (raw === null) return null
  const n = Number(raw.replace(/[^\d,.-]/g, '').replace(/\.(?=\d{3})/g, '').replace(',', '.'))
  return raw.trim() && Number.isFinite(n) ? n : undefined
}

/** Texto do que saiu sozinho ao mover para o fechamento ("" se nada). */
export function autoEventsText(events: { event_name: string; value: number | null; ok: boolean }[] | undefined): string {
  if (!events?.length) return ''
  const parts = events.map(
    (e) =>
      `${e.event_name}${e.value ? ` (${e.value.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' })})` : ''}${
        e.ok ? '' : ' — veja o envio em Conversões'
      }`,
  )
  return `Disparado automaticamente: ${parts.join(', ')}.`
}

export const FunnelProvider = Ctx.Provider
export const useFunnel = () => useContext(Ctx)

/** Carrega o funil da linha. Sem linha (todas as linhas): o padrão. */
export function useFunnelConfig(numberId: number | undefined): FunnelCtx {
  const [funnel, setFunnel] = useState<CrmFunnel>(DEFAULT_FUNNEL)
  const [presets, setPresets] = useState<CrmFunnelPreset[]>([])

  useEffect(() => {
    setFunnel(DEFAULT_FUNNEL)
    if (!numberId) return
    let alive = true
    crmApi
      .funnel(numberId)
      .then((r) => {
        if (!alive) return
        setFunnel({ preset: r.preset, labels: r.labels, hidden: r.hidden })
        setPresets(r.presets)
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [numberId])

  const save = useCallback<FunnelCtx['save']>(
    async (body) => {
      if (!numberId) return
      const r = await crmApi.saveFunnel(numberId, body)
      setFunnel({ preset: r.preset, labels: r.labels, hidden: r.hidden })
      setPresets(r.presets)
    },
    [numberId],
  )

  return build(numberId, funnel, presets, save)
}

/** Botão "Funil: …" + painel para escolher a predefinição ou ajustar os nomes. */
export function FunnelPicker() {
  const { numberId, funnel, presets, save } = useFunnel()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<CrmFunnel>(funnel)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    if (open) {
      setDraft(funnel)
      setErr('')
    }
  }, [open, funnel])

  const current =
    presets.find((p) => p.id === funnel.preset)?.name ?? (funnel.preset === CUSTOM ? 'Personalizado' : 'Padrão')

  if (!numberId) {
    return (
      <span className="text-[11px] text-ink-500">Escolha uma linha no topo para trocar o funil deste cliente.</span>
    )
  }

  const pick = (p: CrmFunnelPreset) => setDraft({ preset: p.id, labels: { ...p.labels }, hidden: [...p.hidden] })
  const edit = (patch: Partial<CrmFunnel>) => setDraft((d) => ({ ...d, ...patch, preset: CUSTOM }))

  async function submit() {
    setBusy(true)
    setErr('')
    try {
      await save({
        preset: draft.preset,
        labels: draft.labels,
        hidden: draft.hidden,
      })
      setOpen(false)
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 rounded-lg border border-ink-700 bg-ink-850 px-2.5 py-1 text-xs text-ink-100 hover:border-ink-500"
      >
        <span className="text-ink-500">Funil:</span>
        <span className="font-semibold">{current}</span>
        <span className="text-ink-500">▾</span>
      </button>

      {open && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-4"
          onClick={() => setOpen(false)}
        >
          <div
            className="w-full max-w-2xl space-y-4 rounded-xl border border-ink-800 bg-ink-900 p-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div>
              <h3 className="text-sm font-semibold text-ink-100">Funil deste cliente</h3>
              <p className="mt-0.5 text-xs text-ink-500">
                Escolha uma predefinição e ajuste os nomes se quiser. Fica salvo só para esta linha. Os leads não mudam
                de etapa: muda só o nome e quais colunas aparecem.
              </p>
            </div>

            <div className="grid gap-2 sm:grid-cols-2">
              {presets.map((p) => {
                const active = draft.preset === p.id
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => pick(p)}
                    className={`rounded-lg border p-3 text-left transition-colors ${
                      active ? 'border-wa-500 bg-wa-900/30' : 'border-ink-800 bg-ink-950 hover:border-ink-600'
                    }`}
                  >
                    <p className="text-xs font-semibold text-ink-100">{p.name}</p>
                    <p className="mt-1 text-[11px] leading-snug text-ink-500">
                      {CRM_STAGES.filter((s) => !p.hidden.includes(s))
                        .map((s) => p.labels[s])
                        .join(' → ')}
                    </p>
                  </button>
                )
              })}
              {draft.preset === CUSTOM && (
                <div className="rounded-lg border border-wa-500 bg-wa-900/30 p-3">
                  <p className="text-xs font-semibold text-ink-100">Personalizado</p>
                  <p className="mt-1 text-[11px] text-ink-500">nomes ajustados abaixo</p>
                </div>
              )}
            </div>

            <div className="space-y-2">
              <p className="text-xs font-semibold text-ink-300">Ajustar nomes e colunas</p>
              {CRM_STAGES.map((s) => {
                const canHide = HIDEABLE.includes(s)
                const hidden = draft.hidden.includes(s)
                return (
                  <div key={s} className="flex items-center gap-3">
                    <div className="flex-1">
                      <Input
                        value={draft.labels[s]}
                        maxLength={32}
                        onChange={(e) =>
                          edit({
                            labels: { ...draft.labels, [s]: e.target.value },
                          })
                        }
                      />
                    </div>
                    <label
                      className={`flex w-36 items-center gap-1.5 text-[11px] ${canHide ? 'text-ink-300' : 'text-ink-600'}`}
                    >
                      <input
                        type="checkbox"
                        disabled={!canHide}
                        checked={!hidden}
                        onChange={(e) =>
                          edit({
                            hidden: e.target.checked ? draft.hidden.filter((x) => x !== s) : [...draft.hidden, s],
                          })
                        }
                      />
                      {canHide ? 'mostrar no kanban' : 'sempre aparece'}
                    </label>
                  </div>
                )
              })}
            </div>

            {err && <Banner tone="bad">{err}</Banner>}

            <div className="flex justify-end gap-2">
              <Button onClick={() => setOpen(false)}>Cancelar</Button>
              <Button variant="primary" disabled={busy} onClick={() => void submit()}>
                {busy ? 'Salvando…' : 'Salvar funil'}
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
