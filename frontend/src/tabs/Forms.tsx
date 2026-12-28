import { useCallback, useEffect, useMemo, useState } from 'react'

import {
  cloneForm, createForm, deleteForm, listForms, updateForm, type FormAiDraft, type FormLine, type LeadForm,
} from '../forms/client'
import { FormAiModal } from '../forms/FormAiModal'
import { FormEditorModal } from '../forms/FormEditorModal'
import { FormResponsesModal } from '../forms/FormResponsesModal'
import { DEFAULT_THEME, quizStarter } from '../forms/formKit'
import {
  Check,
  ClipboardList,
  Copy,
  ExternalLink,
  ImageIcon,
  Inbox,
  Layers,
  X,
  Plus,
  Search,
  Settings2,
  Sparkles,
  Trash2,
} from '../forms/icons'
import { useNumber } from '../numberContext'
import { Banner, Button, Field, Select } from '../ui'

/** Formulários de captação: páginas /f/{slug} no mesmo domínio do painel, usadas
 *  como destino das campanhas. Cada resposta vira conversa no CRM da linha. */
export default function Forms() {
  const { numbers, numberId } = useNumber()
  const [forms, setForms] = useState<LeadForm[]>([])
  const [editing, setEditing] = useState<LeadForm | 'new' | null>(null)
  const [viewing, setViewing] = useState<{ form: LeadForm; tab: 'responses' | 'partials' } | null>(null)
  const [copied, setCopied] = useState(0)
  const [q, setQ] = useState('')
  const [aiOpen, setAiOpen] = useState(false)
  // rascunho da IA: abre o editor pré-preenchido, sem salvar nada antes da revisão
  const [draft, setDraft] = useState<Partial<LeadForm> | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [cloning, setCloning] = useState<LeadForm | null>(null)
  // depois de clonar: o editor abre na cópia com o aviso do que ficou para trás
  const [cloneNote, setCloneNote] = useState<{ line: string; reset: string[] } | null>(null)

  const lines: FormLine[] = useMemo(() => numbers.map((n) => ({ id: n.id, name: n.label })), [numbers])

  const load = useCallback(() => {
    listForms(numberId)
      .then((r) => {
        setForms(r.forms)
        setError(null)
      })
      .catch((e: Error) => setError(e.message))
  }, [numberId])

  useEffect(load, [load])

  const linkOf = (f: LeadForm) => `${window.location.origin}/f/${f.slug}`
  const copiar = async (f: LeadForm) => {
    try {
      await navigator.clipboard.writeText(linkOf(f))
      setCopied(f.id)
      setTimeout(() => setCopied(0), 2000)
    } catch {
      window.prompt('Copie o link:', linkOf(f))
    }
  }
  const toggleAtivo = async (f: LeadForm) => {
    await updateForm(f.id, { active: !f.active })
    load()
  }
  // Vários métodos gerados de uma vez: cada um vira um formulário pausado, com
  // o método no nome para dar para distinguir na lista.
  const criarDaIa = async (gerados: FormAiDraft[], lineId: number) => {
    let criados = 0
    try {
      for (const g of gerados) {
        const comMetodo = g.title.toLowerCase().includes(g.framework_name.toLowerCase())
        await createForm({
          wa_number_id: lineId,
          title: comMetodo ? g.title : `${g.title} — ${g.framework_name}`,
          headline: g.headline,
          description: g.description,
          thank_you: g.thank_you,
          fields: g.fields,
          ...(g.theme ? { theme: { ...DEFAULT_THEME, ...g.theme } } : {}),
          active: false,
        })
        criados += 1
      }
    } catch (e) {
      load()
      const motivo = e instanceof Error ? e.message : 'falha ao salvar'
      throw new Error(`${criados} de ${gerados.length} formulários criados — ${motivo}`)
    }
    setAiOpen(false)
    load()
  }
  const remover = async (f: LeadForm) => {
    if (window.confirm(`Excluir "${f.title}" e todas as respostas?`)) {
      await deleteForm(f.id)
      load()
    }
  }

  const visiveis = useMemo(() => {
    const t = q.trim().toLowerCase()
    if (!t) return forms
    return forms.filter((f) => `${f.title} ${f.headline} ${f.number_label || ''}`.toLowerCase().includes(t))
  }, [forms, q])

  const totais = useMemo(
    () =>
      forms.reduce(
        (a, f) => ({ views: a.views + f.views, leads: a.leads + f.responses, partials: a.partials + f.partials }),
        { views: 0, leads: 0, partials: 0 },
      ),
    [forms],
  )

  return (
    <div className="space-y-5">
      <div className="flex flex-col justify-between gap-3 md:flex-row md:items-center">
        <p className="max-w-2xl text-xs leading-relaxed text-ink-500">
          Páginas de captação para as campanhas, publicadas em{' '}
          <span className="font-mono text-ink-300">{window.location.host}/f/…</span> — as respostas viram conversas no CRM
          da linha, com a jornada da campanha ligada.
          {forms.length > 0 && ` ${totais.views} visitas · ${totais.leads} leads · ${totais.partials} incompletos.`}
        </p>
        <div className="flex items-center gap-2">
          {forms.length > 3 && (
            <div className="relative hidden md:block">
              <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-ink-500" />
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Buscar formulário…"
                className="w-52 rounded-lg border border-ink-700 bg-ink-950 py-2 pl-9 pr-3 text-sm text-ink-100 outline-none focus:border-wa-500"
              />
            </div>
          )}
          <button
            onClick={() => setAiOpen(true)}
            disabled={lines.length === 0}
            className="inline-flex items-center gap-2 rounded-lg border border-wa-500/40 bg-wa-500/10 px-3.5 py-2 text-sm font-semibold text-wa-500 hover:bg-wa-500/20 disabled:opacity-40"
          >
            <Sparkles className="size-4" /> Gerar com IA
          </button>
          <button
            onClick={() => {
              setDraft(null)
              setEditing('new')
            }}
            disabled={lines.length === 0}
            className="inline-flex items-center gap-2 rounded-lg bg-wa-500 px-4 py-2 text-sm font-semibold text-ink-950 hover:bg-wa-600 disabled:opacity-40"
          >
            <Plus className="size-4" /> Novo formulário
          </button>
          <button
            onClick={() => {
              setDraft(quizStarter() as Partial<LeadForm>)
              setEditing('new')
            }}
            disabled={lines.length === 0}
            title="Quiz com pontos por opção e tela de resultado — funil de quiz"
            className="inline-flex items-center gap-2 rounded-lg border border-violet-400/40 bg-violet-500/10 px-3.5 py-2 text-sm font-semibold text-violet-300 hover:bg-violet-500/20 disabled:opacity-40"
          >
            <Sparkles className="size-4" /> Novo quiz
          </button>
        </div>
      </div>

      {error && <Banner tone="bad">{error}</Banner>}
      {lines.length === 0 && <Banner tone="warn">Cadastre uma linha em Conexão antes: o formulário entrega os leads no CRM dela.</Banner>}

      {forms.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-2xl border border-dashed border-ink-700 p-14 text-center">
          <ClipboardList className="size-7 text-ink-600" />
          <p className="max-w-md text-sm text-ink-400">
            Nenhum formulário ainda. Gere um a partir de um método de qualificação (BANT, CHAMP, SPIN…) ou monte do zero —
            o link vira o destino da campanha.
          </p>
          <div className="flex flex-wrap items-center justify-center gap-2">
            <button
              onClick={() => setAiOpen(true)}
              disabled={lines.length === 0}
              className="inline-flex items-center gap-2 rounded-lg bg-wa-500 px-4 py-2 text-sm font-semibold text-ink-950 hover:bg-wa-600 disabled:opacity-40"
            >
              <Sparkles className="size-4" /> Gerar com IA
            </button>
            <button
              onClick={() => {
                setDraft(null)
                setEditing('new')
              }}
              disabled={lines.length === 0}
              className="inline-flex items-center gap-2 rounded-lg border border-ink-700 px-4 py-2 text-sm font-medium text-ink-400 hover:text-ink-100 disabled:opacity-40"
            >
              <Plus className="size-4" /> Criar do zero
            </button>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {visiveis.map((f) => {
            const conv = f.views > 0 ? (f.responses / f.views) * 100 : 0
            return (
              <article
                key={f.id}
                className={`flex flex-col rounded-2xl border bg-ink-900 p-5 transition-colors ${
                  f.active ? 'border-ink-800 hover:border-wa-500/40' : 'border-ink-800 opacity-60'
                }`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    <div
                      className="flex size-10 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-ink-800"
                      style={{ background: f.theme.bg }}
                    >
                      {f.logo_url ? (
                        <img src={f.logo_url} alt="" className="max-h-7 max-w-8 object-contain" />
                      ) : (
                        <ImageIcon className="size-4" style={{ color: f.theme.primary }} />
                      )}
                    </div>
                    <div className="min-w-0">
                      <h3 className="truncate font-semibold text-ink-100">{f.title}</h3>
                      <p className="truncate text-[11px] text-ink-500">
                        {f.number_label ? `${f.number_label} · ` : ''}
                        {f.fields.filter((x) => x.type !== "info").length} pergunta(s)
                        {f.settings.kind === 'quiz' ? ' · quiz' : f.settings.layout === 'page' ? ' · página única' : ''}
                      </p>
                    </div>
                  </div>
                  <button
                    onClick={() => void toggleAtivo(f)}
                    className={`shrink-0 rounded-md px-2 py-1 text-[11px] font-semibold ${
                      f.active ? 'bg-wa-500/15 text-wa-500' : 'bg-white/10 text-ink-400'
                    }`}
                  >
                    {f.active ? 'No ar' : 'Pausado'}
                  </button>
                </div>

                <div className={`mt-3 grid gap-2 text-center ${f.qualification?.enabled ? 'grid-cols-5' : 'grid-cols-4'}`}>
                  <div className="rounded-lg bg-ink-950/50 py-2">
                    <div className="font-mono text-sm font-bold text-ink-100">{f.views}</div>
                    <div className="text-[9px] uppercase text-ink-500">Visitas</div>
                  </div>
                  <div className="rounded-lg bg-ink-950/50 py-2">
                    <div className="font-mono text-sm font-bold text-wa-500">{f.responses}</div>
                    <div className="text-[9px] uppercase text-ink-500">Leads</div>
                  </div>
                  <button
                    onClick={() => setViewing({ form: f, tab: 'partials' })}
                    title="Começaram a preencher e não enviaram"
                    className="rounded-lg bg-ink-950/50 py-2 hover:bg-white/5"
                  >
                    <div className="font-mono text-sm font-bold text-amber-300">{f.partials}</div>
                    <div className="text-[9px] uppercase text-ink-500">Incompletos</div>
                  </button>
                  {f.qualification?.enabled && (
                    <button
                      onClick={() => setViewing({ form: f, tab: 'responses' })}
                      title="Leads que bateram os critérios de qualificação (ou marcados na mão)"
                      className="rounded-lg bg-ink-950/50 py-2 hover:bg-white/5"
                    >
                      <div className="font-mono text-sm font-bold text-sky-300">{f.qualified}</div>
                      <div className="text-[9px] uppercase text-ink-500">Qualificados</div>
                    </button>
                  )}
                  <div className="rounded-lg bg-ink-950/50 py-2">
                    <div className="font-mono text-sm font-bold text-wa-400">{conv.toFixed(0)}%</div>
                    <div className="text-[9px] uppercase text-ink-500">Conversão</div>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  <button
                    onClick={() => setEditing(f)}
                    className="inline-flex items-center gap-1 rounded-md border border-ink-700 px-2 py-1.5 text-xs font-medium text-ink-200 hover:bg-white/5"
                  >
                    <Settings2 className="size-3.5" /> Configurar
                  </button>
                  <button
                    onClick={() => setViewing({ form: f, tab: 'responses' })}
                    className="inline-flex items-center gap-1 rounded-md border border-ink-700 px-2 py-1.5 text-xs text-ink-200 hover:bg-white/5"
                  >
                    <Inbox className="size-3.5" /> Respostas
                  </button>
                  <button
                    onClick={() => void copiar(f)}
                    className="inline-flex items-center gap-1 rounded-md border border-ink-700 px-2 py-1.5 text-xs text-ink-200 hover:bg-white/5"
                  >
                    {copied === f.id ? <Check className="size-3.5 text-wa-500" /> : <Copy className="size-3.5" />} Link
                  </button>
                  <a
                    href={linkOf(f)}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded-md border border-ink-700 px-2 py-1.5 text-xs text-ink-200 hover:bg-white/5"
                  >
                    <ExternalLink className="size-3.5" /> Abrir
                  </a>
                  <button
                    onClick={() => setCloning(f)}
                    title="Copiar este formulário para outra linha"
                    className="inline-flex items-center gap-1 rounded-md border border-ink-700 px-2 py-1.5 text-xs text-ink-200 hover:bg-white/5"
                  >
                    <Layers className="size-3.5" /> Clonar
                  </button>
                  <button
                    onClick={() => void remover(f)}
                    title="Excluir"
                    className="ml-auto rounded-md p-1.5 text-ink-500 hover:text-red-300"
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </div>
              </article>
            )
          })}
          {visiveis.length === 0 && (
            <p className="col-span-full rounded-2xl border border-dashed border-ink-700 p-10 text-center text-sm text-ink-500">
              Nenhum formulário corresponde a “{q}”.
            </p>
          )}
        </div>
      )}

      {cloning && (
        <CloneModal
          form={cloning}
          lines={lines}
          onClose={() => setCloning(null)}
          onCloned={(copy, reset) => {
            setCloning(null)
            load()
            setCloneNote({ line: copy.number_label ?? '', reset })
            setEditing(copy)
          }}
        />
      )}
      {cloneNote && editing && editing !== 'new' && (
        <div className="fixed inset-x-0 top-3 z-[60] mx-auto w-[min(640px,calc(100%-32px))]">
          <div className="flex items-start gap-3 rounded-xl border border-wa-500/30 bg-ink-900 px-4 py-3 text-xs leading-relaxed text-ink-200 shadow-2xl">
            <div className="flex-1">
              <strong className="text-wa-500">Clonado para {cloneNote.line || 'a linha escolhida'}</strong> — a cópia está
              pausada, com link próprio.{' '}
              {cloneNote.reset.length > 0
                ? `Configure de novo: ${cloneNote.reset.join('; ')}.`
                : 'Revise e ative quando estiver pronta.'}
            </div>
            <button onClick={() => setCloneNote(null)} className="text-ink-500 hover:text-ink-200" title="fechar">
              <X className="size-4" />
            </button>
          </div>
        </div>
      )}
      {editing && (
        <FormEditorModal
          form={editing === 'new' ? null : editing}
          clients={lines}
          defaultLine={numberId ?? 0}
          draft={editing === 'new' ? draft : null}
          onClose={() => {
            setEditing(null)
            setDraft(null)
            setCloneNote(null)
          }}
          onSaved={() => {
            setEditing(null)
            setDraft(null)
            setCloneNote(null)
            load()
          }}
        />
      )}
      {aiOpen && (
        <FormAiModal
          clients={lines}
          defaultLine={numberId ?? 0}
          onClose={() => setAiOpen(false)}
          onCreateAll={criarDaIa}
          onUse={(g) => {
            setDraft({
              title: g.title,
              headline: g.headline,
              description: g.description,
              thank_you: g.thank_you,
              fields: g.fields,
              ...(g.theme ? { theme: { ...DEFAULT_THEME, ...g.theme } } : {}),
            })
            setAiOpen(false)
            setEditing('new')
          }}
        />
      )}
      {viewing && (
        <FormResponsesModal
          form={viewing.form}
          initialTab={viewing.tab}
          onClose={() => {
            setViewing(null)
            load()
          }}
        />
      )}
    </div>
  )
}

/** Escolhe a linha de destino. A cópia sai pausada; o que é do cliente (Pixel
 *  próprio, número, aviso, planilha, webhook) fica para configurar na nova linha. */
function CloneModal({
  form,
  lines,
  onClose,
  onCloned,
}: {
  form: LeadForm
  lines: FormLine[]
  onClose: () => void
  onCloned: (copy: LeadForm, reset: string[]) => void
}) {
  const others = lines.filter((l) => l.id !== form.wa_number_id)
  const [target, setTarget] = useState<number>(others[0]?.id ?? form.wa_number_id ?? 0)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const same = target === form.wa_number_id

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/70 p-4 pt-24 backdrop-blur-sm" onClick={onClose}>
      <div
        className="w-full max-w-md space-y-4 rounded-2xl border border-ink-700 bg-ink-900 p-5 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-ink-100">Clonar formulário</h3>
            <p className="mt-0.5 text-xs text-ink-500">“{form.title}”</p>
          </div>
          <button onClick={onClose} className="text-ink-500 hover:text-ink-200" title="fechar">
            <X className="size-4" />
          </button>
        </div>

        <Field label="Para qual linha">
          <Select value={target} onChange={(e) => setTarget(Number(e.target.value))}>
            {lines.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
                {l.id === form.wa_number_id ? ' (mesma linha — duplicar)' : ''}
              </option>
            ))}
          </Select>
        </Field>

        <p className="text-[11px] leading-relaxed text-ink-500">
          Vão junto perguntas, textos, visual, logo, qualificação e mensagem de primeiro atendimento. A cópia sai{' '}
          <strong className="text-ink-300">pausada</strong>, com link novo e sem respostas.
          {!same &&
            ' Pixel e token próprios, número do WhatsApp, aviso da equipe, planilha e webhook são do cliente e ficam em branco — o evento passa a usar o Pixel da nova linha.'}
        </p>

        {err && <Banner tone="bad">{err}</Banner>}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancelar
          </Button>
          <Button
            variant="primary"
            disabled={busy || !target}
            onClick={async () => {
              setBusy(true)
              setErr(null)
              try {
                const r = await cloneForm(form.id, target)
                onCloned(r.form, r.reset)
              } catch (e) {
                setErr((e as Error).message)
                setBusy(false)
              }
            }}
          >
            {busy ? 'clonando…' : same ? 'Duplicar' : 'Clonar'}
          </Button>
        </div>
      </div>
    </div>
  )
}
