// "Revelar" de uma credencial salva da linha (token de anúncios, da CAPI, chave do
// app…). Só admin, pedindo a senha de novo; o valor some sozinho depois de 1 minuto.
import { useEffect, useState } from 'react'

import { numbersApi } from './api'
import { useAuth } from './authContext'

const HIDE_AFTER_MS = 60_000

export function RevealSecret({ numberId, field }: {
  numberId: number
  /** meta_ads_token | meta_capi_token | meta_app_secret | access_token | app_secret */
  field: string
}) {
  const { isAdmin } = useAuth()
  const [step, setStep] = useState<'idle' | 'ask' | 'shown'>('idle')
  const [password, setPassword] = useState('')
  const [value, setValue] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (step !== 'shown') return
    const t = window.setTimeout(() => { setValue(''); setStep('idle') }, HIDE_AFTER_MS)
    return () => window.clearTimeout(t)
  }, [step])
  // trocou de linha: nada do valor anterior fica na tela
  useEffect(() => { setStep('idle'); setValue(''); setPassword(''); setErr('') }, [numberId, field])

  if (!isAdmin) return null

  const reveal = async () => {
    setBusy(true); setErr('')
    try {
      const r = await numbersApi.reveal(numberId, field, password)
      setValue(r.value); setStep('shown')
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Não foi possível revelar.')
    } finally { setBusy(false); setPassword('') }
  }
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch { /* o valor está visível para copiar à mão */ }
  }

  if (step === 'idle') {
    return (
      <button type="button" onClick={() => setStep('ask')}
        className="mt-1 text-[11px] font-medium text-wa-500 hover:underline">
        👁 Revelar o salvo
      </button>
    )
  }
  if (step === 'ask') {
    return (
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        <input type="password" autoFocus value={password} placeholder="sua senha do painel"
          onChange={(e) => setPassword(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && password) void reveal() }}
          className="w-44 rounded-md border border-ink-700 bg-ink-950 px-2 py-1 text-xs text-ink-100 outline-none focus:border-wa-500" />
        <button type="button" onClick={() => void reveal()} disabled={!password || busy}
          className="rounded-md bg-wa-500 px-2 py-1 text-[11px] font-semibold text-ink-950 disabled:opacity-40">
          {busy ? '…' : 'Mostrar'}
        </button>
        <button type="button" onClick={() => { setStep('idle'); setErr(''); setPassword('') }}
          className="text-[11px] text-ink-500 hover:text-ink-200">cancelar</button>
        {err && <span className="w-full text-[11px] text-red-300">{err}</span>}
      </div>
    )
  }
  return (
    <div className="mt-1.5 space-y-1">
      <code className="block max-h-24 overflow-y-auto break-all rounded-md border border-amber-500/30 bg-ink-950 px-2 py-1.5 font-mono text-[11px] text-amber-200">
        {value}
      </code>
      <div className="flex items-center gap-3 text-[11px]">
        <button type="button" onClick={() => void copy()} className="font-medium text-wa-500 hover:underline">
          {copied ? '✓ copiado' : 'copiar'}
        </button>
        <button type="button" onClick={() => { setValue(''); setStep('idle') }} className="text-ink-400 hover:text-ink-100">
          ocultar
        </button>
        <span className="text-ink-500">some sozinho em 1 minuto</span>
      </div>
    </div>
  )
}
