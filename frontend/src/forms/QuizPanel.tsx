// Quiz: o mesmo formulário, com pontos por opção e uma tela de resultado.
// O servidor soma os pontos das opções marcadas e escolhe o primeiro resultado
// (na ordem desta lista) cuja faixa cobre a pontuação — a página pública nunca
// recebe os pontos nem as faixas.
import { ArrowDown, ArrowUp, Plus, Trash2 } from './icons';
import type { LeadFormField, LeadFormSettings, QuizResult } from './client';
import { OPTION_TYPES } from './formKit';
import { INPUT, SettingRow, Toggle } from './editorUi';

/** Menor e maior pontuação possíveis com as perguntas atuais. */
export function quizRange(fields: LeadFormField[]): { min: number; max: number } {
  let min = 0;
  let max = 0;
  for (const f of fields) {
    if (!OPTION_TYPES.includes(f.type)) continue;
    const pts = f.options.map((o) => Number(f.points?.[o] || 0));
    if (!pts.length) continue;
    if (f.type === "multi") {
      // marca quantas quiser: soma só os positivos (máx.) ou só os negativos (mín.)
      max += pts.filter((p) => p > 0).reduce((a, b) => a + b, 0);
      min += pts.filter((p) => p < 0).reduce((a, b) => a + b, 0);
    } else {
      const lo = Math.min(...pts);
      const hi = Math.max(...pts);
      // pergunta opcional pode ficar sem resposta (0 ponto)
      max += f.required ? hi : Math.max(hi, 0);
      min += f.required ? lo : Math.min(lo, 0);
    }
  }
  return { min: round(min), max: round(max) };
}

const round = (n: number) => Math.round(n * 100) / 100;

/** Resultado que a pontuação teria (mesma regra do servidor). */
export function pickResult(results: QuizResult[], score: number): QuizResult | null {
  return results.find((r) => (r.min == null || score >= r.min) && (r.max == null || score <= r.max)) ?? null;
}

function numOrNull(v: string): number | null {
  const t = v.trim().replace(",", ".");
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
}

export function QuizPanel({ settings, onSettings, fields }: {
  settings: LeadFormSettings;
  onSettings: (patch: Partial<LeadFormSettings>) => void;
  fields: LeadFormField[];
}) {
  const on = settings.kind === "quiz";
  const results = settings.quiz_results || [];
  const range = quizRange(fields);
  const scored = fields.some((f) => Object.values(f.points || {}).some((p) => Number(p)));
  const setResults = (list: QuizResult[]) => onSettings({ quiz_results: list });
  const patch = (i: number, p: Partial<QuizResult>) => setResults(results.map((r, j) => (j === i ? { ...r, ...p } : r)));
  const move = (i: number, dir: -1 | 1) => {
    const j = i + dir;
    if (j < 0 || j >= results.length) return;
    const arr = [...results];
    [arr[i], arr[j]] = [arr[j], arr[i]];
    setResults(arr);
  };
  // pontuações sem resultado, nos inteiros da faixa possível (amostra para avisar)
  const gaps: number[] = [];
  if (on && results.length && range.max - range.min <= 500) {
    for (let s = Math.ceil(range.min); s <= Math.floor(range.max); s++) {
      if (!pickResult(results, s)) gaps.push(s);
    }
  }

  return (
    <>
      <SettingRow label="Este formulário é um quiz"
        hint="Cada opção das perguntas de escolha ganha pontos (e imagem, se quiser). No fim, o lead vê o resultado da faixa de pontos dele."
        help="Tudo do formulário continua valendo: CRM, WhatsApp, Pixel/CAPI, qualificação, planilha e webhook.">
        <Toggle checked={on} onChange={(v) => onSettings({ kind: v ? "quiz" : "form", ...(v ? { layout: "step" } : {}) })} />
      </SettingRow>
      {on && (
        <>
          <div className="rounded-xl border border-ink-800 bg-ink-950/50 px-4 py-3 text-xs leading-relaxed text-ink-400">
            {scored ? (
              <>Pontuação possível com as perguntas atuais: <b className="text-ink-100">{range.min}</b> a{" "}
                <b className="text-ink-100">{range.max}</b> pontos.</>
            ) : (
              <>Nenhuma opção tem pontos ainda — defina os pontos em cada pergunta de escolha, logo abaixo das opções.</>
            )}
            {" "}O quiz é mostrado uma pergunta por vez. Coloque as perguntas de nome e WhatsApp no fim: o lead preenche para ver o resultado.
          </div>

          <div className="space-y-2">
            <p className="text-sm font-semibold">Resultados</p>
            <p className="text-[11px] text-ink-400">
              Vale o primeiro da lista cuja faixa cobre a pontuação. Limite vazio = sem limite.
            </p>
            {results.map((r, i) => (
              <div key={r.id} className="rounded-xl border border-ink-800 bg-ink-950/50 p-3">
                <div className="flex items-center gap-2">
                  <span className="flex size-6 shrink-0 items-center justify-center rounded-md bg-white/5 font-mono text-[11px] font-bold text-ink-400">
                    {i + 1}
                  </span>
                  <input className={`${INPUT} flex-1`} value={r.title} placeholder="Título do resultado (ex.: Perfil Decidido)"
                    onChange={(e) => patch(i, { title: e.target.value })} />
                  <button type="button" onClick={() => move(i, -1)} disabled={i === 0} title="Subir"
                    className="p-1 text-ink-400 hover:text-ink-100 disabled:opacity-25"><ArrowUp className="size-4" /></button>
                  <button type="button" onClick={() => move(i, 1)} disabled={i === results.length - 1} title="Descer"
                    className="p-1 text-ink-400 hover:text-ink-100 disabled:opacity-25"><ArrowDown className="size-4" /></button>
                  <button type="button" onClick={() => setResults(results.filter((_, j) => j !== i))} title="Excluir"
                    className="p-1 text-ink-400 hover:text-red-300"><Trash2 className="size-4" /></button>
                </div>
                <div className="mt-2 grid gap-2 sm:grid-cols-[1fr_1fr]">
                  <label className="text-[11px] font-medium text-ink-400">
                    De (pontos)
                    <input className={`${INPUT} mt-1`} inputMode="decimal" placeholder="sem mínimo"
                      defaultValue={r.min ?? ""} onBlur={(e) => patch(i, { min: numOrNull(e.target.value) })} />
                  </label>
                  <label className="text-[11px] font-medium text-ink-400">
                    Até (pontos)
                    <input className={`${INPUT} mt-1`} inputMode="decimal" placeholder="sem máximo"
                      defaultValue={r.max ?? ""} onBlur={(e) => patch(i, { max: numOrNull(e.target.value) })} />
                  </label>
                </div>
                <textarea className={`${INPUT} mt-2 min-h-[60px] resize-y`} value={r.text}
                  placeholder="Texto do resultado — o que isso significa e qual o próximo passo"
                  onChange={(e) => patch(i, { text: e.target.value })} />
                <input className={`${INPUT} mt-2`} value={r.image} placeholder="Imagem do resultado (URL, opcional)"
                  onChange={(e) => patch(i, { image: e.target.value.trim() })} />
              </div>
            ))}
            <button type="button"
              onClick={() => setResults([...results, {
                id: `r${Date.now().toString(36)}`, title: "", text: "", image: "", min: null, max: null,
              }])}
              className="flex w-full items-center justify-center gap-2 rounded-xl border border-dashed border-wa-500/40 bg-wa-500/5 py-2.5 text-sm font-semibold text-wa-500 transition-colors hover:bg-wa-500/10">
              <Plus className="size-4" /> Adicionar resultado
            </button>
            {gaps.length > 0 && (
              <p className="text-[11px] text-amber-300">
                Sem resultado para {gaps.length > 6 ? `${gaps.slice(0, 6).join(", ")}…` : gaps.join(", ")} ponto(s) —
                quem cair aí vê só a mensagem de obrigado.
              </p>
            )}
          </div>

          <SettingRow label="Mostrar o resultado na tela final"
            hint="Título, texto e imagem do resultado aparecem no lugar da mensagem de obrigado.">
            <Toggle checked={settings.quiz_show_result} onChange={(v) => onSettings({ quiz_show_result: v })} />
          </SettingRow>
          <SettingRow label="Mostrar a pontuação" hint="Exibe “Você fez X pontos” junto do resultado.">
            <Toggle checked={settings.quiz_show_score} onChange={(v) => onSettings({ quiz_show_score: v })} />
          </SettingRow>
          <SettingRow label="Levar o resultado na mensagem do WhatsApp"
            hint="Com “Abrir o WhatsApp da linha ao terminar” ligado, a mensagem pronta ganha “Meu resultado: X”."
            help="Ou escreva {resultado} e {pontos} na própria mensagem pronta (Comportamento → Depois do envio).">
            <Toggle checked={settings.quiz_result_in_whatsapp} onChange={(v) => onSettings({ quiz_result_in_whatsapp: v })} />
          </SettingRow>
        </>
      )}
    </>
  );
}

/** Pontos e imagem de cada opção, dentro do cartão da pergunta. */
export function QuizOptionsEditor({ f, onPatch }: { f: LeadFormField; onPatch: (patch: Partial<LeadFormField>) => void }) {
  const points = f.points || {};
  const images = f.images || {};
  return (
    <div className="mt-2 rounded-lg border border-ink-800 bg-ink-950/60 p-2">
      <p className="text-[11px] font-medium text-ink-400">Quiz — pontos e imagem de cada opção</p>
      <div className="mt-1.5 space-y-1.5">
        {f.options.map((o) => (
          <div key={o} className="grid grid-cols-[minmax(0,1fr)_72px_minmax(0,1.3fr)] items-center gap-1.5">
            <span className="truncate text-xs text-ink-200" title={o}>{o}</span>
            <input className="rounded-md border border-ink-700 bg-ink-950 px-2 py-1 text-right font-mono text-xs outline-none focus:border-wa-500/70"
              inputMode="decimal" placeholder="0" title="Pontos desta opção"
              defaultValue={points[o] ?? ""}
              onBlur={(e) => {
                const n = numOrNull(e.target.value);
                const next = { ...points };
                if (n == null || n === 0) delete next[o]; else next[o] = n;
                onPatch({ points: next });
              }} />
            <input className="rounded-md border border-ink-700 bg-ink-950 px-2 py-1 text-xs outline-none focus:border-wa-500/70"
              placeholder="imagem (URL, opcional)" value={images[o] ?? ""}
              onChange={(e) => {
                const v = e.target.value.trim();
                const next = { ...images };
                if (!v) delete next[o]; else next[o] = v;
                onPatch({ images: next });
              }} />
          </div>
        ))}
      </div>
    </div>
  );
}
