// Foto, áudio, vídeo, figurinha e documento dentro da bolha da conversa do CRM.
// O arquivo não vem com a conversa: é pedido a /api/crm/messages/{id}/media
// (que busca na Evolution/Cloud API) só quando aparece na tela ou quando o
// usuário clica em ouvir/assistir — 300 mensagens com anexo não travam a tela.
import { useEffect, useRef, useState } from 'react'

import { fetchBlob, type CrmMedia } from './api'

// só tipos que o navegador mostra sem executar nada; o resto vira download
// genérico — um "documento" text/html aberto pelo blob rodaria na origem do painel
const SAFE = /^(image\/(jpeg|png|webp|gif)|audio\/[\w.+-]+|video\/(mp4|3gpp|webm|quicktime)|application\/pdf)$/

function safeBlob(b: Blob): Blob {
  const type = (b.type || '').split(';')[0].trim().toLowerCase()
  return new Blob([b], { type: SAFE.test(type) ? type : 'application/octet-stream' })
}

// um arquivo por mensagem, reaproveitado entre conversas abertas de novo
const urls = new Map<number, Promise<string>>()

function mediaUrl(messageId: number): Promise<string> {
  let p = urls.get(messageId)
  if (!p) {
    p = fetchBlob(`/api/crm/messages/${messageId}/media`).then((b) => URL.createObjectURL(safeBlob(b)))
    // falhou: tira do cache para o "tentar de novo" pedir outra vez
    p.catch(() => urls.delete(messageId))
    urls.set(messageId, p)
  }
  return p
}

function useMedia(messageId: number, start: boolean) {
  const [url, setUrl] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tries, setTries] = useState(0)
  useEffect(() => {
    if (!start) return
    let alive = true
    setError(null)
    mediaUrl(messageId)
      .then((u) => alive && setUrl(u))
      .catch((e) => alive && setError((e as Error).message))
    return () => {
      alive = false
    }
  }, [messageId, start, tries])
  return { url, error, retry: () => setTries((n) => n + 1) }
}

/** Carrega quando a bolha entra na tela (como o WhatsApp Web faz com as fotos). */
function useVisible<T extends Element>() {
  const ref = useRef<T>(null)
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el || visible) return
    if (typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setVisible(true)
        io.disconnect()
      }
    }, { rootMargin: '300px' })
    io.observe(el)
    return () => io.disconnect()
  }, [visible])
  return { ref, visible }
}

const duration = (s: number | null) => (s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : '')

function Failure({ error, retry }: { error: string; retry: () => void }) {
  return (
    <div className="flex items-start gap-2 rounded-md bg-ink-950/40 px-2 py-1.5 text-[11.5px] text-red-300">
      <span className="min-w-0 flex-1">{error}</span>
      <button type="button" onClick={retry} className="shrink-0 underline hover:text-red-200">
        tentar de novo
      </button>
    </div>
  )
}

function Lightbox({ url, onClose }: { url: string; onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div
      role="dialog"
      aria-label="Foto"
      onClick={onClose}
      className="fixed inset-0 z-50 flex flex-col items-center justify-center bg-black/90 p-4"
    >
      <div className="absolute right-4 top-4 flex gap-2" onClick={(e) => e.stopPropagation()}>
        <a href={url} download className="rounded-full bg-white/10 px-3 py-1.5 text-xs text-white hover:bg-white/20">
          Baixar
        </a>
        <button type="button" onClick={onClose} className="rounded-full bg-white/10 px-3 py-1.5 text-xs text-white hover:bg-white/20">
          Fechar ✕
        </button>
      </div>
      <img src={url} alt="" className="max-h-[90vh] max-w-full rounded object-contain" onClick={(e) => e.stopPropagation()} />
    </div>
  )
}

function ImageMedia({ id, media }: { id: number; media: CrmMedia }) {
  const { ref, visible } = useVisible<HTMLDivElement>()
  const { url, error, retry } = useMedia(id, visible)
  const [open, setOpen] = useState(false)
  const sticker = media.kind === 'sticker'
  const thumb = media.thumb ? `data:image/jpeg;base64,${media.thumb}` : null
  return (
    <div ref={ref} className="mb-1">
      {error ? (
        <>
          {thumb && <img src={thumb} alt="" className="mb-1 w-56 max-w-full rounded-md opacity-60 blur-[2px]" />}
          <Failure error={error} retry={retry} />
        </>
      ) : url ? (
        <button type="button" onClick={() => !sticker && setOpen(true)} className="block" title={sticker ? undefined : 'Ver foto'}>
          <img
            src={url}
            alt={media.caption || 'foto'}
            className={sticker ? 'h-32 w-32 object-contain' : 'max-h-80 w-64 max-w-full rounded-md object-cover'}
          />
        </button>
      ) : (
        <div className="relative w-64 max-w-full overflow-hidden rounded-md bg-ink-950/40">
          {thumb ? (
            <img src={thumb} alt="" className="w-full blur-sm" />
          ) : (
            <div className={sticker ? 'h-32 w-32' : 'h-40'} />
          )}
          <span className="absolute inset-0 grid place-items-center text-[11px] text-chat-muted">carregando foto…</span>
        </div>
      )}
      {open && url && <Lightbox url={url} onClose={() => setOpen(false)} />}
    </div>
  )
}

function PlayIcon() {
  return (
    <svg viewBox="0 0 24 24" className="h-5 w-5" fill="currentColor">
      <path d="M8 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5Z" />
    </svg>
  )
}

function AudioMedia({ id, media }: { id: number; media: CrmMedia }) {
  const [start, setStart] = useState(false)
  const { url, error, retry } = useMedia(id, start)
  return (
    <div className="mb-1 w-72 max-w-full">
      {error ? (
        <Failure error={error} retry={retry} />
      ) : url ? (
        <audio src={url} controls autoPlay className="h-10 w-full" />
      ) : (
        <button
          type="button"
          onClick={() => setStart(true)}
          className="flex w-full items-center gap-3 rounded-full bg-ink-950/30 py-1.5 pl-1.5 pr-4 text-left hover:bg-ink-950/50"
        >
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-wa-500 text-ink-950">
            {start ? <span className="h-3 w-3 animate-pulse rounded-full bg-ink-950" /> : <PlayIcon />}
          </span>
          <span className="flex-1">
            <span className="block text-[12.5px] text-chat-text">
              {media.voice ? '🎤 Mensagem de voz' : '🎵 Áudio'}
            </span>
            <span className="block text-[11px] text-chat-muted">
              {start ? 'carregando…' : `ouvir${media.seconds ? ` · ${duration(media.seconds)}` : ''}`}
            </span>
          </span>
        </button>
      )}
    </div>
  )
}

function VideoMedia({ id, media }: { id: number; media: CrmMedia }) {
  const [start, setStart] = useState(false)
  const { url, error, retry } = useMedia(id, start)
  const thumb = media.thumb ? `data:image/jpeg;base64,${media.thumb}` : null
  if (error) return <div className="mb-1"><Failure error={error} retry={retry} /></div>
  if (url) return <video src={url} controls autoPlay className="mb-1 max-h-80 w-64 max-w-full rounded-md bg-black" />
  return (
    <button
      type="button"
      onClick={() => setStart(true)}
      className="relative mb-1 block w-64 max-w-full overflow-hidden rounded-md bg-ink-950/50"
    >
      {thumb ? <img src={thumb} alt="" className="w-full" /> : <div className="h-36" />}
      <span className="absolute inset-0 grid place-items-center">
        <span className="grid h-12 w-12 place-items-center rounded-full bg-black/60 text-white">
          {start ? <span className="h-3 w-3 animate-pulse rounded-full bg-white" /> : <PlayIcon />}
        </span>
      </span>
      {media.seconds && (
        <span className="absolute bottom-1 left-1.5 text-[11px] text-white drop-shadow">🎥 {duration(media.seconds)}</span>
      )}
    </button>
  )
}

function DocumentMedia({ id, media }: { id: number; media: CrmMedia }) {
  const [start, setStart] = useState(false)
  const { url, error, retry } = useMedia(id, start)
  const name = media.filename || 'documento'
  useEffect(() => {
    if (!url || !start) return
    const a = document.createElement('a')
    a.href = url
    a.download = name
    a.click()
    setStart(false)
  }, [url])
  return (
    <div className="mb-1 w-64 max-w-full">
      <button
        type="button"
        onClick={() => setStart(true)}
        className="flex w-full items-center gap-2 rounded-md bg-ink-950/30 px-2.5 py-2 text-left hover:bg-ink-950/50"
      >
        <span className="text-xl">📄</span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[12.5px] text-chat-text">{name}</span>
          <span className="block text-[11px] text-chat-muted">{start ? 'baixando…' : 'baixar'}</span>
        </span>
      </button>
      {error && <div className="mt-1"><Failure error={error} retry={retry} /></div>}
    </div>
  )
}

export function MessageMedia({ id, media }: { id: number; media: CrmMedia }) {
  if (media.kind === 'image' || media.kind === 'sticker') return <ImageMedia id={id} media={media} />
  if (media.kind === 'audio') return <AudioMedia id={id} media={media} />
  if (media.kind === 'video') return <VideoMedia id={id} media={media} />
  return <DocumentMedia id={id} media={media} />
}
