import { useEffect, useState } from 'react'

import { crmApi, type LineCustomEvent } from './api'

/** Eventos personalizados que a linha cadastrou em Rastreamento (cache por linha). */
const lineEventsCache = new Map<number, Promise<LineCustomEvent[]>>()
export function useLineCustomEvents(numberId: number | null | undefined) {
  const [events, setEvents] = useState<LineCustomEvent[]>([])
  useEffect(() => {
    if (numberId == null) {
      setEvents([])
      return
    }
    let alive = true
    let pending = lineEventsCache.get(numberId)
    if (!pending) {
      pending = crmApi.customEvents(numberId).then((r) => r.events)
      lineEventsCache.set(numberId, pending)
    }
    pending
      .then((evs) => alive && setEvents(evs))
      .catch(() => {
        lineEventsCache.delete(numberId)
      })
    return () => {
      alive = false
    }
  }, [numberId])
  return events
}

/** A tela de Rastreamento salvou: o CRM relê na próxima vez que abrir a conversa. */
export function forgetLineCustomEvents(numberId: number) {
  lineEventsCache.delete(numberId)
}
