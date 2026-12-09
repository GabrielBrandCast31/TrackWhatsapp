// DESCARTAVEL: compara o teste rapido na v21.0 e na v26.0 da Graph API.
// Para apagar: este arquivo, a linha em Tracking.tsx e backend/app/routers/tmp_version_test.py.
import { useState } from 'react'
import { request } from '../api'
import { Button, Card } from '../ui'

type Row = { version: string; format: string; event_id: string; ok: boolean; response: unknown }

export default function TmpVersionTest({ numberId }: { numberId: number }) {
  const [rows, setRows] = useState<Row[] | null>(null)
  const [code, setCode] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  async function run() {
    setBusy(true)
    setErr('')
    setRows(null)
    try {
      const r = await request<{ test_code: string; results: Row[] }>(`/api/tmp-version-test/${numberId}`, { method: 'POST' })
      setRows(r.results)
      setCode(r.test_code)
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="[TEMPORÁRIO] Teste de versão da API — v21.0 × v26.0" subtitle="Mesmo evento (Lead, último lead de anúncio, código de teste salvo), enviado nas duas versões.">
      <div className="space-y-3 text-sm">
        <Button onClick={run} disabled={busy}>{busy ? 'Enviando…' : 'Disparar nas duas versões'}</Button>
        {err && <p className="text-red-400">{err}</p>}
        {rows && (
          <>
            <p className="text-ink-400">Procure estes IDs na coluna "Identificação do evento" em Eventos de teste (código {code}):</p>
            <table className="w-full text-left">
              <thead><tr className="text-ink-400"><th>Versão</th><th>Formato</th><th>event_id</th><th>Meta</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.event_id}>
                    <td className="font-semibold">{r.version}</td>
                    <td>{r.format}</td>
                    <td className="font-mono">{r.event_id}</td>
                    <td className={r.ok ? 'text-green-400' : 'text-red-400'} title={JSON.stringify(r.response)}>{r.ok ? 'aceitou' : 'erro'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </div>
    </Card>
  )
}
