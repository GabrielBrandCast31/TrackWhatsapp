import { useState } from 'react'

import { crmApi } from './api'
import { useFunnel } from './funnel'
import { Button, Input, Select } from './ui'

function isoDay(d: Date) {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** Botão + popover: abre o relatório comercial da semana (página pronta pro cliente, salva em PDF). */
export function CommercialReportButton({ numberId, label }: { numberId?: number; label?: string }) {
  const { presets } = useFunnel()
  const [open, setOpen] = useState(false)
  const [start, setStart] = useState(() => isoDay(new Date(Date.now() - 6 * 86400000)))
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const end = (() => {
    const d = new Date(`${start}T12:00:00`)
    d.setDate(d.getDate() + 6)
    return isoDay(d)
  })()
  const br = (iso: string) => iso.split('-').reverse().join('/')

  const run = async (mode: 'open' | 'download') => {
    // a aba precisa abrir no clique (antes do await), senão o navegador bloqueia
    const tab = mode === 'open' ? window.open('', '_blank') : null
    setBusy(true)
    setError(null)
    try {
      const blob = await crmApi.commercialReport(numberId, start, model)
      const url = URL.createObjectURL(new Blob([blob], { type: 'text/html' }))
      if (tab) {
        tab.location.href = url
      } else {
        const a = document.createElement('a')
        const who = (label || 'todas-as-linhas').normalize('NFD').replace(/[^A-Za-z0-9_-]+/g, '-')
        a.href = url
        a.download = `relatorio-comercial-${who}-${start}-a-${end}.html`
        document.body.appendChild(a)
        a.click()
        a.remove()
      }
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
      setOpen(false)
    } catch (e) {
      tab?.close()
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="relative">
      <Button size="sm" onClick={() => setOpen((v) => !v)}>
        Relatório semanal
      </Button>
      {open && (
        <div className="absolute right-0 z-30 mt-2 w-80 space-y-3 rounded-xl border border-ink-700 bg-ink-900 p-3 shadow-xl">
          <div>
            <p className="text-xs font-semibold text-ink-100">Relatório comercial para o cliente</p>
            <p className="mt-0.5 text-[11px] leading-snug text-ink-500">
              Só leads de anúncio de {label ?? 'todas as suas linhas'}: funil, origem, campanhas, dia a dia, destaques e
              a lista de leads. Abre numa aba pronta para “Salvar em PDF”.
            </p>
          </div>
          <label className="block space-y-1">
            <span className="text-[11px] text-ink-400">Semana começando em</span>
            <Input type="date" value={start} onChange={(e) => e.target.value && setStart(e.target.value)} />
            <span className="block text-[11px] text-ink-500">
              {br(start)} a {br(end)}
            </span>
          </label>
          <label className="block space-y-1">
            <span className="text-[11px] text-ink-400">Modelo do relatório</span>
            <Select value={model} onChange={(e) => setModel(e.target.value)}>
              <option value="">Funil desta linha (o do kanban)</option>
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
          </label>
          {error && <p className="text-[11px] text-red-300">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button size="sm" disabled={busy} onClick={() => void run('download')}>
              baixar .html
            </Button>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void run('open')}>
              {busy ? 'gerando…' : 'Abrir relatório'}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
