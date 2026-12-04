// Busca da caixa de conversas do CRM. Duas formas, sobre as mesmas mensagens:
//
// * Palavra-chave — como a do WhatsApp Web: procura o texto em todas as
//   mensagens de todas as campanhas (ignora o filtro de origem), sem diferenciar
//   maiúsculas e acentos, e lista as conversas e cada mensagem que bate, com o
//   trecho. Clicar abre a conversa já na mensagem.
// * Perguntar à IA — a pergunta em linguagem natural ("quem pediu preço de
//   implante essa semana?"); a IA lê os trechos e aponta as conversas, com o motivo.
import { useEffect, useState } from 'react'

import { crmApi, type CrmAiSearchResult, type CrmContact, type CrmSearchResult } from './api'
import { SourceTag } from './LeadSource'

export type SearchMode = 'palavra' | 'ia'

const fold = (t: string) => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()

/** Destaca o termo no trecho, sem ligar para acento e maiúscula. */
function Highlight({ text, term }: { text: string; term: string }) {
  const f = fold(text)
  const t = fold(term.trim())
  if (!t) return <>{text}</>
  const parts: React.ReactNode[] = []
  let i = 0
  let at = f.indexOf(t)
  while (at >= 0 && parts.length < 20) {
    parts.push(text.slice(i, at))
    parts.push(
      <mark key={at} className="rounded-sm bg-transparent font-semibold text-wa-500">
        {text.slice(at, at + t.length)}
      </mark>,
    )
    i = at + t.length
    at = f.indexOf(t, i)
  }
  parts.push(text.slice(i))
  return <>{parts}</>
}

function day(iso: string) {
  const d = new Date(iso)
  const today = new Date()
  if (d.toDateString() === today.toDateString()) return d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })
  const y = new Date(today)
  y.setDate(today.getDate() - 1)
  if (d.toDateString() === y.toDateString()) return 'Ontem'
  return d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit', year: '2-digit' })
}

const who = (c: CrmContact) => c.name || c.phone_e164 || c.wa_id

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <p className="px-4 pb-1 pt-3 text-[12px] font-medium uppercase tracking-wide text-wa-500">{children}</p>
}

function KeywordResults({ q, scope, onOpen }: {
  q: string; scope: number | undefined; onOpen: (contactId: number, messageId: number | null) => void
}) {
  const [res, setRes] = useState<CrmSearchResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const term = q.trim()
    if (fold(term).length < 2) {
      setRes(null)
      return
    }
    let alive = true
    setBusy(true)
    const t = window.setTimeout(() => {
      crmApi
        .search(term, scope)
        .then((r) => alive && (setRes(r), setError(null)))
        .catch((e) => alive && setError((e as Error).message))
        .finally(() => alive && setBusy(false))
    }, 300)
    return () => {
      alive = false
      window.clearTimeout(t)
    }
  }, [q, scope])

  if (fold(q.trim()).length < 2) {
    return <p className="px-4 py-8 text-center text-xs text-chat-muted">Digite ao menos 2 letras.</p>
  }
  if (error) return <p className="px-4 py-8 text-center text-xs text-red-300">{error}</p>
  if (!res) return <p className="px-4 py-8 text-center text-xs text-chat-muted">procurando…</p>

  const byId = new Map(res.message_contacts.map((c) => [c.id, c]))
  return (
    <div className={busy ? 'opacity-60' : ''}>
      {res.contacts.length > 0 && (
        <>
          <SectionTitle>Conversas</SectionTitle>
          {res.contacts.map((c) => (
            <button key={c.id} type="button" onClick={() => onOpen(c.id, null)}
              className="flex w-full flex-col gap-0.5 border-b border-chat-line px-4 py-2.5 text-left hover:bg-chat-header">
              <span className="flex items-baseline justify-between gap-2">
                <span className="truncate text-[14.5px] text-chat-text"><Highlight text={who(c)} term={q} /></span>
                {c.last_message_at && <span className="shrink-0 text-[11px] text-chat-muted">{day(c.last_message_at)}</span>}
              </span>
              <span className="flex items-center gap-2">
                <span className="truncate font-mono text-[11.5px] text-chat-muted">{c.phone_e164 || c.wa_id}</span>
                <SourceTag source={c.source} compact />
              </span>
            </button>
          ))}
        </>
      )}
      <SectionTitle>Mensagens{res.messages.length >= 120 ? ' (as 120 mais recentes)' : ''}</SectionTitle>
      {res.messages.length === 0 ? (
        <p className="px-4 py-4 text-xs text-chat-muted">Nenhuma mensagem com “{res.q}”.</p>
      ) : (
        res.messages.map((m) => {
          const c = byId.get(m.contact_id)
          return (
            <button key={m.id} type="button" onClick={() => onOpen(m.contact_id, m.id)}
              className="flex w-full flex-col gap-0.5 border-b border-chat-line px-4 py-2.5 text-left hover:bg-chat-header">
              <span className="flex items-baseline justify-between gap-2">
                <span className="truncate text-[14px] text-chat-text">{c ? who(c) : `#${m.contact_id}`}</span>
                <span className="shrink-0 text-[11px] text-chat-muted">{day(m.sent_at)}</span>
              </span>
              <span className="line-clamp-2 text-[12.5px] leading-snug text-chat-muted">
                {m.direction === 'out' && <span className="text-chat-muted">Você: </span>}
                <Highlight text={m.snippet} term={q} />
              </span>
              {c && <span className="mt-0.5"><SourceTag source={c.source} compact /></span>}
            </button>
          )
        })
      )}
    </div>
  )
}

function AiResults({ q, scope, onOpen }: {
  q: string; scope: number | undefined; onOpen: (contactId: number, messageId: number | null) => void
}) {
  const [res, setRes] = useState<CrmAiSearchResult | null>(null)
  const [asked, setAsked] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const ask = async () => {
    const question = q.trim()
    if (question.length < 3) return
    setBusy(true)
    setError(null)
    try {
      setRes(await crmApi.searchAi(question, scope))
      setAsked(question)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <div className="px-4 pt-3">
        <button type="button" onClick={() => void ask()} disabled={busy || q.trim().length < 3}
          className="flex w-full items-center justify-center gap-2 rounded-lg bg-wa-500 px-3 py-2 text-[13px] font-semibold text-ink-950 hover:brightness-110 disabled:opacity-50">
          {busy ? 'A IA está lendo as conversas…' : asked && asked === q.trim() ? '↻ Perguntar de novo' : '✨ Perguntar à IA'}
        </button>
        <p className="mt-1.5 text-[11px] leading-snug text-chat-muted">
          Escreva como falaria com alguém da equipe: “quem pediu orçamento essa semana?”, “quem reclamou do preço?”,
          “quem mandou foto do exame?”.
        </p>
      </div>
      {error && <p className="px-4 py-4 text-xs text-red-300">{error}</p>}
      {res && (
        <div className={busy ? 'opacity-60' : ''}>
          <div className="mx-4 mt-3 rounded-lg bg-chat-header px-3 py-2.5">
            <p className="text-[13px] leading-snug text-chat-text">{res.answer}</p>
            {res.terms.length > 0 && (
              <p className="mt-1 text-[11px] text-chat-muted">
                {res.source === 'ia' ? 'Procurou por: ' : 'Palavras: '}{res.terms.slice(0, 10).join(', ')}
              </p>
            )}
          </div>
          {res.results.length > 0 && <SectionTitle>{res.results.length} conversa(s)</SectionTitle>}
          {res.results.map((r) => (
            <button key={r.contact.id} type="button" onClick={() => onOpen(r.contact.id, r.messages[0]?.id ?? null)}
              className="flex w-full flex-col gap-1 border-b border-chat-line px-4 py-2.5 text-left hover:bg-chat-header">
              <span className="flex items-baseline justify-between gap-2">
                <span className="truncate text-[14px] text-chat-text">{who(r.contact)}</span>
                {r.contact.last_message_at && <span className="shrink-0 text-[11px] text-chat-muted">{day(r.contact.last_message_at)}</span>}
              </span>
              {r.reason && <span className="text-[12.5px] leading-snug text-wa-500">{r.reason}</span>}
              {r.messages.slice(0, 2).map((m) => (
                <span key={m.id} className="line-clamp-2 border-l-2 border-chat-line pl-2 text-[12px] italic leading-snug text-chat-muted">
                  {m.direction === 'out' ? 'Você: ' : ''}“{m.text}”
                </span>
              ))}
              <span className="mt-0.5"><SourceTag source={r.contact.source} compact /></span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/** Painel que toma o lugar da lista enquanto há texto na busca. */
export function CrmSearchPanel({ q, numberId, multiLine, mode, setMode, onOpen }: {
  q: string
  numberId?: number
  /** o usuário tem mais de uma linha: mostra "todas as linhas" */
  multiLine: boolean
  mode: SearchMode
  setMode: (m: SearchMode) => void
  onOpen: (contactId: number, messageId: number | null) => void
}) {
  const [allLines, setAllLines] = useState(false)
  const scope = allLines ? undefined : numberId
  const tab = (m: SearchMode) =>
    `flex-1 rounded-md px-2 py-1 text-[12px] transition-colors ${
      mode === m ? 'bg-wa-900 text-wa-500' : 'text-chat-muted hover:text-chat-text'}`
  return (
    <div>
      <div className="sticky top-0 z-[1] space-y-1.5 border-b border-chat-line bg-chat-panel px-3 pb-2 pt-1">
        <div className="flex gap-1 rounded-lg bg-chat-header p-0.5">
          <button type="button" className={tab('palavra')} onClick={() => setMode('palavra')}>Palavra-chave</button>
          <button type="button" className={tab('ia')} onClick={() => setMode('ia')}>✨ Perguntar à IA</button>
        </div>
        <p className="flex items-center justify-between gap-2 text-[11px] text-chat-muted">
          <span>Em todas as campanhas{allLines ? ' e linhas' : ' desta linha'}</span>
          {multiLine && (
            <label className="flex cursor-pointer items-center gap-1">
              <input type="checkbox" checked={allLines} onChange={(e) => setAllLines(e.target.checked)} className="accent-wa-500" />
              todas as linhas
            </label>
          )}
        </p>
      </div>
      {mode === 'palavra' ? (
        <KeywordResults q={q} scope={scope} onOpen={onOpen} />
      ) : (
        <AiResults q={q} scope={scope} onOpen={onOpen} />
      )}
    </div>
  )
}
