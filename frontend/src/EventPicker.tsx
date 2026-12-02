import { useEffect, useState } from 'react'

import { Input, Select } from './ui'

/** Valor do <option> que abre o campo de nome livre — nunca vai para o backend. */
const CUSTOM = '__custom_pick__'
const CUSTOM_MAX = 50
const CUSTOM_RE = /^[A-Za-z][A-Za-z0-9_]*$/

type CatalogEvent = { name: string; label: string; accepts_value?: boolean }

/** Mesma regra do backend (`services.rules.event_name_error`). */
export function customEventError(name: string): string | null {
  const v = name.trim()
  if (!v) return 'Informe o nome do evento.'
  if (v.length > CUSTOM_MAX) return `No máximo ${CUSTOM_MAX} caracteres.`
  if (!CUSTOM_RE.test(v)) return 'Só letras sem acento, números e _, começando por letra.'
  return null
}

/**
 * Select com os eventos do catálogo + “Evento personalizado…”. Um nome que não
 * está no catálogo é tratado como personalizado e aparece no campo de texto.
 *
 * `emptyLabel` adiciona a opção vazia (valor "") no topo — usada onde “vazio”
 * significa “padrão”.
 */
export default function EventPicker({
  value,
  onChange,
  events,
  emptyLabel,
  optionSuffix,
}: {
  value: string
  onChange: (name: string) => void
  events: CatalogEvent[]
  emptyLabel?: string
  optionSuffix?: (name: string) => string
}) {
  const known = (name: string) => events.some((e) => e.name === name)
  const [custom, setCustom] = useState(() => value !== '' && !known(value))

  // trocou de regra/linha por fora: reavalia se o valor atual é personalizado
  useEffect(() => {
    if (value !== '' && !known(value)) setCustom(true)
    else if (known(value)) setCustom(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, events])

  const error = custom && value !== '' ? customEventError(value) : null

  return (
    <div className="space-y-2">
      <Select
        value={custom ? CUSTOM : value}
        onChange={(e) => {
          if (e.target.value === CUSTOM) {
            setCustom(true)
            onChange('')
          } else {
            setCustom(false)
            onChange(e.target.value)
          }
        }}
      >
        {emptyLabel !== undefined && <option value="">{emptyLabel}</option>}
        {events.map((e) => (
          <option key={e.name} value={e.name}>
            {e.label}
            {optionSuffix?.(e.name) ?? ''}
          </option>
        ))}
        <option value={CUSTOM}>✏️ Evento personalizado…</option>
      </Select>
      {custom && (
        <div className="space-y-1">
          <Input
            autoFocus={value === ''}
            value={value}
            maxLength={CUSTOM_MAX}
            placeholder="AgendamentoConfirmado"
            onChange={(e) => onChange(e.target.value.replace(/\s+/g, ''))}
          />
          {error ? (
            <p className="text-[11px] text-red-300">{error}</p>
          ) : (
            <p className="text-[11px] leading-snug text-ink-500">
              Sai com esse nome pela API de Conversões, com o <code className="font-mono">ctwa_clid</code> do anúncio.
              No Gerenciador de Eventos, crie uma conversão personalizada com ele para usar na campanha.
            </p>
          )}
        </div>
      )}
    </div>
  )
}
