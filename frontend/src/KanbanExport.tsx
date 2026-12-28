// Exporta colunas do kanban (orçamento enviado, follow-up…) como uma lista pronta
// para o WhatsApp: o cliente recebe quem precisa de retorno, com telefone e link
// direto para a conversa. Copiar, baixar CSV, abrir no WhatsApp ou mandar pela
// própria linha.
import { useEffect, useMemo, useState } from 'react'

import { CRM_STAGES, crmApi, type CrmContact, type CrmStage } from './api'

const BRL = (v: number) => v.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' })
// wa.me com texto muito longo falha em alguns celulares
const WA_ME_MAX = 3500

function phoneOf(c: CrmContact): string {
  const d = (c.phone_e164 || '').replace(/\D/g, '')
  if (d) return d
  return /^\d{10,15}$/.test(c.wa_id) ? c.wa_id : ''
}

function prettyPhone(d: string): string {
  const m = /^55(\d{2})(\d{4,5})(\d{4})$/.exec(d)
  return m ? `(${m[1]}) ${m[2]}-${m[3]}` : d ? `+${d}` : ''
}

const day = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' }) : ''
const dayTime = (iso: string) =>
  new Date(iso).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })

function ago(iso: string | null): string {
  if (!iso) return ''
  const h = Math.max(0, (Date.now() - new Date(iso).getTime()) / 3600000)
  if (h < 1) return 'agora há pouco'
  if (h < 48) return `há ${Math.round(h)} h`
  return `há ${Math.round(h / 24)} dias`
}

interface Opts { value: boolean; link: boolean; status: boolean; lastMsg: boolean }

function valueOf(c: CrmContact): number | null {
  return c.deal_value || c.quote_value || c.conversion_value || null
}

function buildText(groups: { label: string; rows: CrmContact[] }[], opts: Opts): string {
  const out: string[] = [`*📋 Contatos para retorno — ${new Date().toLocaleDateString('pt-BR')}*`]
  for (const g of groups) {
    out.push('', `*${g.label}* (${g.rows.length})`)
    if (!g.rows.length) out.push('_nenhum contato_')
    g.rows.forEach((c, i) => {
      const phone = phoneOf(c)
      out.push(`${i + 1}. *${(c.name || '').trim() || 'Sem nome'}*${phone ? ` — ${prettyPhone(phone)}` : ' — sem telefone'}`)
      const v = valueOf(c)
      if (opts.value && v) out.push(`   💰 ${BRL(v)}`)
      if (opts.status) {
        const bits: string[] = []
        if (c.last_message_at) bits.push(`última conversa ${day(c.last_message_at)} (${ago(c.last_message_at)})`)
        if (c.last_message_at) bits.push(c.last_message_from_me ? 'esperando o cliente responder' : '⚠️ cliente aguardando resposta')
        if (bits.length) out.push(`   🗓 ${bits.join(' · ')}`)
        if (c.next_followup) {
          out.push(`   ${c.next_followup.kind === 'retorno' ? '↩ Retorno combinado' : '⏱ Follow-up'} programado: ${dayTime(c.next_followup.due_at)}`)
        }
      }
      if (opts.lastMsg && c.last_message_body) {
        const body = c.last_message_body.replace(/\s+/g, ' ').trim()
        out.push(`   💬 ${c.last_message_from_me ? 'Você' : 'Cliente'}: “${body.length > 90 ? `${body.slice(0, 89)}…` : body}”`)
      }
      if (opts.link && phone) out.push(`   https://wa.me/${phone}`)
    })
  }
  return out.join('\n')
}

function csv(groups: { label: string; rows: CrmContact[] }[]): string {
  const cell = (v: string) => {
    const t = String(v ?? '')
    return `"${(/^[=+\-@\t\r]/.test(t) ? `'${t}` : t).replace(/"/g, '""')}"`
  }
  const lines = [['Etapa', 'Nome', 'Telefone', 'Valor', 'Última conversa', 'Quem falou por último', 'Próximo retorno', 'Link'].map(cell).join(';')]
  for (const g of groups) {
    for (const c of g.rows) {
      const phone = phoneOf(c)
      const v = valueOf(c)
      lines.push([
        g.label, c.name || '', prettyPhone(phone), v ? String(v).replace('.', ',') : '',
        c.last_message_at ? new Date(c.last_message_at).toLocaleString('pt-BR') : '',
        c.last_message_at ? (c.last_message_from_me ? 'Equipe' : 'Cliente') : '',
        c.next_followup ? dayTime(c.next_followup.due_at) : '',
        phone ? `https://wa.me/${phone}` : '',
      ].map(cell).join(';'))
    }
  }
  return lines.join('\r\n')
}

export function KanbanExportModal({ rows, initial, visible, label, numberId, onClose }: {
  rows: CrmContact[]
  /** coluna clicada: já vem marcada */
  initial: CrmStage
  /** colunas que aparecem no kanban */
  visible: CrmStage[]
  label: (s: CrmStage) => string
  /** linha aberta; sem ela (todas as linhas) a lista vai só por copiar/baixar */
  numberId?: number
  onClose: () => void
}) {
  const followupStage: CrmStage[] = visible.includes('followup') && initial !== 'followup' ? ['followup'] : []
  const [stages, setStages] = useState<CrmStage[]>([initial, ...followupStage])
  const [opts, setOpts] = useState<Opts>({ value: true, link: true, status: true, lastMsg: false })
  const [to, setTo] = useState('')
  const [canSend, setCanSend] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (!numberId) return
    crmApi.sendListTarget(numberId)
      .then((t) => { setTo(t.phone || ''); setCanSend(t.can_send) })
      .catch(() => setCanSend(false))
  }, [numberId])
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose])

  // na ordem do funil; dentro da coluna, quem está parado há mais tempo primeiro
  const groups = useMemo(() => CRM_STAGES.filter((s) => stages.includes(s)).map((s) => ({
    label: label(s),
    rows: rows.filter((c) => c.stage === s)
      .sort((a, b) => (a.last_message_at || '').localeCompare(b.last_message_at || '')),
  })), [rows, stages, label])
  const total = groups.reduce((n, g) => n + g.rows.length, 0)
  const text = useMemo(() => buildText(groups, opts), [groups, opts])
  const toDigits = to.replace(/\D/g, '')

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch { window.prompt('Copie a lista:', text) }
  }
  const download = () => {
    const blob = new Blob(['\ufeff' + csv(groups)], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `contatos-retorno-${new Date().toISOString().slice(0, 10)}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }
  const send = async () => {
    if (!numberId) return
    setBusy(true); setMsg(null)
    try {
      const r = await crmApi.sendList(numberId, toDigits, text)
      setMsg({ ok: true, text: `Lista enviada para ${prettyPhone(r.to)} pelo WhatsApp da linha.` })
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : 'Não foi possível enviar.' })
    } finally { setBusy(false) }
  }

  const chk = (k: keyof Opts, l: string) => (
    <label className="flex items-center gap-1.5 text-xs text-ink-300">
      <input type="checkbox" checked={opts[k]} onChange={(e) => setOpts({ ...opts, [k]: e.target.checked })}
        className="accent-wa-500" />
      {l}
    </label>
  )

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/70 p-4 backdrop-blur-sm"
      onClick={onClose}>
      <div onClick={(e) => e.stopPropagation()}
        className="my-6 w-full max-w-2xl rounded-2xl border border-ink-700 bg-ink-900 p-5 shadow-2xl">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-base font-semibold text-ink-100">Exportar lista para retorno</h3>
            <p className="text-xs text-ink-400">
              Mande para o seu cliente os contatos que precisam de follow-up — com telefone e link direto para a conversa.
            </p>
          </div>
          <button onClick={onClose} className="text-ink-500 hover:text-ink-100" title="Fechar (Esc)">✕</button>
        </div>

        <p className="mt-4 text-[11px] font-medium uppercase tracking-wide text-ink-500">Colunas</p>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {visible.map((s) => {
            const on = stages.includes(s)
            const n = rows.filter((c) => c.stage === s).length
            return (
              <button key={s} type="button"
                onClick={() => setStages(on ? stages.filter((x) => x !== s) : [...stages, s])}
                className={`rounded-full border px-3 py-1 text-xs transition-colors ${
                  on ? 'border-wa-500 bg-wa-500/15 text-ink-100' : 'border-ink-700 text-ink-400 hover:bg-white/5'}`}>
                {label(s)} <span className="opacity-60">{n}</span>
              </button>
            )
          })}
        </div>

        <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5">
          {chk('value', 'Valor (orçamento/venda)')}
          {chk('status', 'Última conversa e retorno programado')}
          {chk('link', 'Link wa.me')}
          {chk('lastMsg', 'Última mensagem')}
        </div>

        <pre className="mt-3 max-h-72 overflow-y-auto whitespace-pre-wrap rounded-xl border border-ink-800 bg-ink-950/60 p-3 font-sans text-xs leading-relaxed text-ink-200">
          {text}
        </pre>
        <p className="mt-1 text-[11px] text-ink-500">
          {total} contato(s) · quem está parado há mais tempo aparece primeiro em cada coluna.
        </p>

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button onClick={() => void copy()} disabled={!total}
            className="rounded-lg border border-ink-700 px-3 py-1.5 text-xs font-medium text-ink-200 hover:bg-white/5 disabled:opacity-40">
            {copied ? '✓ Copiado' : 'Copiar texto'}
          </button>
          <button onClick={download} disabled={!total}
            className="rounded-lg border border-ink-700 px-3 py-1.5 text-xs font-medium text-ink-200 hover:bg-white/5 disabled:opacity-40">
            Baixar CSV (Excel)
          </button>
        </div>

        <div className="mt-4 rounded-xl border border-ink-800 bg-ink-950/40 p-3">
          <p className="text-xs font-semibold text-ink-100">Mandar no WhatsApp do cliente</p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <input value={to} onChange={(e) => setTo(e.target.value)} placeholder="5531999999999"
              className="w-48 rounded-lg border border-ink-700 bg-ink-950 px-3 py-1.5 font-mono text-xs text-ink-100 outline-none focus:border-wa-500" />
            {numberId && canSend && (
              <button onClick={() => void send()} disabled={busy || !total || toDigits.length < 10}
                className="rounded-lg bg-wa-500 px-3 py-1.5 text-xs font-semibold text-ink-950 hover:brightness-110 disabled:opacity-40">
                {busy ? 'Enviando…' : 'Enviar pela linha'}
              </button>
            )}
            <a href={toDigits.length >= 10 && total ? `https://wa.me/${toDigits}?text=${encodeURIComponent(text)}` : undefined}
              target="_blank" rel="noreferrer"
              className={`rounded-lg border border-ink-700 px-3 py-1.5 text-xs font-medium text-ink-200 hover:bg-white/5 ${
                toDigits.length >= 10 && total ? '' : 'pointer-events-none opacity-40'}`}>
              Abrir no meu WhatsApp
            </a>
          </div>
          <p className="mt-2 text-[11px] leading-relaxed text-ink-500">
            {numberId && canSend
              ? 'O número já vem com o da própria linha (cai no “Você” do WhatsApp do cliente) — troque pelo número pessoal dele se preferir. '
              : 'Abre o seu WhatsApp com a lista pronta para mandar. '}
            {text.length > WA_ME_MAX && '“Abrir no meu WhatsApp” pode cortar uma lista tão longa: use Copiar ou Enviar pela linha.'}
          </p>
          {msg && <p className={`mt-2 text-xs ${msg.ok ? 'text-wa-500' : 'text-red-300'}`}>{msg.text}</p>}
        </div>
      </div>
    </div>
  )
}
