// DESCARTAVEL: descobre por que o teste rapido nao aparece em "Eventos de teste".
// Para apagar: este arquivo, a linha em Tracking.tsx e backend/app/routers/tmp_version_test.py.
import { useState } from 'react'
import { request } from '../api'
import { Button, Card, Json } from '../ui'

type Row = { key: string; label: string; event_name: string; event_id: string; ok: boolean; http_status: number | null; response: unknown; sent: unknown }
type Res = { test_code: string; version: string; lead: string; page_id: string; ctwa_clid: string; results: Row[] }

export default function TmpVersionTest({ numberId }: { numberId: number }) {
  const [res, setRes] = useState<Res | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  async function run() {
    setBusy(true)
    setErr('')
    setRes(null)
    try {
      setRes(await request<Res>(`/api/tmp-version-test/${numberId}`, { method: 'POST' }))
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="[TEMPORÁRIO] Por que não aparece em Eventos de teste?" subtitle="Manda 5 variações do evento (v26.0). Veja quais aparecem no Gerenciador de Eventos.">
      <div className="space-y-3 text-sm">
        <Button onClick={run} disabled={busy}>{busy ? 'Enviando…' : 'Disparar as 5 variações'}</Button>
        {err && <p className="text-red-400">{err}</p>}
        {res && (
          <>
            <p className="text-ink-400">
              Código {res.test_code} · {res.version} · lead {res.lead} · page_id {res.page_id} · ctwa_clid {res.ctwa_clid.slice(0, 18)}…
            </p>
            <table className="w-full text-left">
              <thead><tr className="text-ink-400"><th>#</th><th>Variação</th><th>Evento</th><th>event_id</th><th>Meta</th></tr></thead>
              <tbody>
                {res.results.map((r) => (
                  <tr key={r.key} className="align-top">
                    <td className="font-semibold">{r.key}</td>
                    <td>{r.label}</td>
                    <td>{r.event_name}</td>
                    <td className="font-mono">{r.event_id}</td>
                    <td className={r.ok ? 'text-green-400' : 'text-red-400'}>{r.ok ? 'aceitou' : `erro ${r.http_status ?? ''}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <details>
              <summary className="cursor-pointer text-ink-400">ver o que foi enviado e as respostas</summary>
              <Json value={res.results.map((r) => ({ variacao: r.key, enviado: r.sent, resposta: r.response }))} max={2000} />
            </details>
          </>
        )}
      </div>
    </Card>
  )
}
