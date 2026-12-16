import { useState } from 'react'

import { crmApi } from './api'
import { Button, Input } from './ui'

function isoDay(d: Date) {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** Botão + popover: baixa o relatório comercial (Excel) da semana — só leads de anúncio. */
export function CommercialReportButton({ numberId, label }: { numberId?: number; label?: string }) {
  const [open, setOpen] = useState(false)
  const [start, setStart] = useState(() => isoDay(new Date(Date.now() - 6 * 86400000)))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const end = (() => {
    const d = new Date(`${start}T12:00:00`)
    d.setDate(d.getDate() + 6)
    return isoDay(d)
  })()
  const br = (iso: string) => iso.split('-').reverse().join('/')

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      const who = (label || 'todas-as-linhas').replace(/[^A-Za-z0-9_-]+/g, '-')
      await crmApi.commercialReport(numberId, start, `relatorio-comercial-${who}-${start}-a-${end}.xlsx`)
      setOpen(false)
    } catch (e) {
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
        <div className="absolute right-0 z-30 mt-2 w-72 space-y-3 rounded-xl border border-ink-700 bg-ink-900 p-3 shadow-xl">
          <div>
            <p className="text-xs font-semibold text-ink-100">Relatório comercial (Excel)</p>
            <p className="mt-0.5 text-[11px] leading-snug text-ink-500">
              Só leads de anúncio de {label ?? 'todas as suas linhas'}: origem, campanha, etapa, orçamentos, vendas,
              conversões, IA e formulário.
            </p>
          </div>
          <label className="block space-y-1">
            <span className="text-[11px] text-ink-400">Semana começando em</span>
            <Input type="date" value={start} onChange={(e) => e.target.value && setStart(e.target.value)} />
            <span className="block text-[11px] text-ink-500">
              {br(start)} a {br(end)}
            </span>
          </label>
          {error && <p className="text-[11px] text-red-300">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button size="sm" onClick={() => setOpen(false)}>
              cancelar
            </Button>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void run()}>
              {busy ? 'gerando…' : 'Baixar .xlsx'}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
