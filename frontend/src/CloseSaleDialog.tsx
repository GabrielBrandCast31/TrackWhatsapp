import { useState } from 'react'
import { createRoot } from 'react-dom/client'

export type CloseSale = { deal_value?: number; closed_on?: string }

function today() {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function parseMoney(raw: string): number | undefined {
  const n = Number(raw.replace(/[^\d,.-]/g, '').replace(/\.(?=\d{3})/g, '').replace(',', '.'))
  return raw.trim() && Number.isFinite(n) ? n : undefined
}

function Dialog({
  title,
  initial,
  onDone,
}: {
  title: string
  initial: { value?: number | null; date?: string | null }
  onDone: (r: CloseSale | null) => void
}) {
  const [value, setValue] = useState(initial.value ? String(initial.value).replace('.', ',') : '')
  const [date, setDate] = useState(initial.date ?? today())
  const future = date > today()
  const submit = () => {
    if (future) return
    const out: CloseSale = {}
    const v = parseMoney(value)
    if (v !== undefined) out.deal_value = v
    if (date) out.closed_on = date
    onDone(out)
  }
  return (
    <div
      className="fixed inset-0 z-[100] grid place-items-center bg-black/60 p-4"
      onMouseDown={(e) => e.target === e.currentTarget && onDone(null)}
    >
      <form
        className="w-full max-w-sm space-y-4 rounded-2xl border border-ink-700 bg-ink-900 p-5 shadow-2xl"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
        onKeyDown={(e) => e.key === 'Escape' && onDone(null)}
      >
        <div>
          <p className="text-sm font-semibold text-ink-100">{title}</p>
          <p className="mt-0.5 text-[11.5px] text-ink-500">Com o valor, sai o Purchase com ele para o Meta.</p>
        </div>
        <label className="block space-y-1">
          <span className="text-[11.5px] text-ink-300">Valor da venda (R$)</span>
          <input
            autoFocus
            inputMode="decimal"
            placeholder="0,00"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            className="w-full rounded-lg border border-ink-700 bg-ink-950 px-3 py-2 text-sm text-ink-100 outline-none focus:border-wa-500"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-[11.5px] text-ink-300">
            Data da venda <span className="text-ink-500">— opcional, recomendado</span>
          </span>
          <input
            type="date"
            max={today()}
            value={date}
            onChange={(e) => setDate(e.target.value)}
            className="w-full rounded-lg border border-ink-700 bg-ink-950 px-3 py-2 text-sm text-ink-100 outline-none focus:border-wa-500"
          />
          <span className={`block text-[11px] ${future ? 'text-red-300' : 'text-ink-500'}`}>
            {future
              ? 'A data da venda não pode ser no futuro.'
              : 'Quando a venda aconteceu de fato — é a data que entra nos relatórios.'}
          </span>
        </label>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => onDone(null)}
            className="rounded-lg border border-ink-700 px-3 py-1.5 text-xs text-ink-300 hover:bg-white/5"
          >
            cancelar
          </button>
          <button
            type="submit"
            disabled={future}
            className="rounded-lg bg-wa-500 px-3 py-1.5 text-xs font-semibold text-ink-950 hover:brightness-110 disabled:opacity-40"
          >
            Confirmar venda
          </button>
        </div>
      </form>
    </div>
  )
}

/** Pergunta valor e data da venda. null = o usuário cancelou. */
export function askCloseSale(
  title: string,
  initial: { value?: number | null; date?: string | null } = {},
): Promise<CloseSale | null> {
  return new Promise((resolve) => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const root = createRoot(host)
    const done = (r: CloseSale | null) => {
      root.unmount()
      host.remove()
      resolve(r)
    }
    root.render(<Dialog title={title} initial={initial} onDone={done} />)
  })
}
