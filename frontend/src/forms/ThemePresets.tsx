// Galeria de temas prontos: cada cartão é uma miniatura da página pública com
// as cores, a fonte e os cantos do tema. Usada no editor (Aparência) e na
// geração com IA, para o formulário já nascer com a cara certa.
import { Check } from './icons';
import type { LeadFormTheme } from './client';
import {
  FONT_STACK, RADIUS_PX, THEME_PRESETS, contrastOn, matchPreset, pageBackground, withAlpha,
  type ThemePreset,
} from './formKit';

export function ThemePresetPicker({ value, onPick, compact = false }: {
  value: Partial<LeadFormTheme>;
  onPick: (preset: ThemePreset) => void;
  /** grade mais densa, para caber na coluna lateral do modal de IA */
  compact?: boolean;
}) {
  const ativo = matchPreset(value)?.id;
  return (
    <div className={`grid gap-2 ${compact ? "grid-cols-2" : "grid-cols-2 sm:grid-cols-3 xl:grid-cols-5"}`}>
      {THEME_PRESETS.map((p) => {
        const on = p.id === ativo;
        const t = { ...p.theme, button: "" } as LeadFormTheme;
        const r = Math.min(RADIUS_PX[p.theme.radius], 12);
        return (
          <button key={p.id} type="button" onClick={() => onPick(p)} aria-pressed={on} title={p.hint}
            className={`group overflow-hidden rounded-xl border text-left transition-colors ${
              on ? "border-wa-500 ring-2 ring-wa-500/30" : "border-ink-700 hover:border-wa-500/50"}`}>
            <div className={`relative flex flex-col justify-between px-2.5 py-2 ${compact ? "h-16" : "h-20"}`}
              style={{ background: pageBackground(t), color: p.theme.text, fontFamily: FONT_STACK[p.theme.font] }}>
              <div>
                <div className="text-[11px] font-semibold leading-tight">Sua pergunta</div>
                <div className="mt-1 h-1.5 w-3/4 rounded-full" style={{ background: withAlpha(p.theme.text, 0.18) }} />
              </div>
              <span className="self-start px-2 py-0.5 text-[9px] font-semibold"
                style={{ background: p.theme.primary, color: contrastOn(p.theme.primary), borderRadius: r }}>
                Enviar
              </span>
              {on && (
                <span className="absolute right-1.5 top-1.5 flex size-4 items-center justify-center rounded-full bg-wa-500 text-ink-950">
                  <Check className="size-3" />
                </span>
              )}
            </div>
            <div className="border-t border-ink-800 bg-ink-950 px-2.5 py-1.5">
              <p className={`text-xs font-semibold ${on ? "text-wa-500" : "text-ink-100"}`}>{p.name}</p>
              {!compact && <p className="truncate text-[10px] text-ink-400">{p.hint}</p>}
            </div>
          </button>
        );
      })}
    </div>
  );
}
