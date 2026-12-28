// Peças compartilhadas entre o editor (aba Formulários) e a página pública (/f/{slug}):
// defaults iguais aos do backend (app/forms.py), mapas de aparência e o preparo da
// logo da empresa (redimensionada no navegador e salva como data URI).
import type {
  LeadFormField, LeadFormFieldType, LeadFormSettings, LeadFormTheme,
} from './client';

// Mesma paleta do painel (WhatsApp Web escuro) — o cliente troca na aba Aparência.
export const DEFAULT_THEME: LeadFormTheme = {
  primary: "#25d366", bg: "#0b141a", text: "#e9edef", button: "Enviar",
  font: "sans", radius: "xl", gradient: true,
};

/** Tema pronto: cores, fonte, cantos e gradiente de uma vez. O texto do botão
 *  fica de fora de propósito — é conteúdo do formulário, não aparência. */
export interface ThemePreset {
  id: string;
  name: string;
  hint: string;
  theme: Omit<LeadFormTheme, "button">;
}

export const THEME_PRESETS: ThemePreset[] = [
  { id: "whatsapp", name: "WhatsApp", hint: "Escuro, verde, o padrão",
    theme: { primary: "#25d366", bg: "#0b141a", text: "#e9edef", font: "sans", radius: "xl", gradient: true } },
  { id: "brandcast", name: "Brandcast", hint: "Roxo da agência",
    theme: { primary: "#8b5cf6", bg: "#0f0a1e", text: "#f4f4f5", font: "sans", radius: "xl", gradient: true } },
  { id: "clinica", name: "Clínica", hint: "Claro e confiável — saúde",
    theme: { primary: "#0ea5e9", bg: "#f8fafc", text: "#0f172a", font: "sans", radius: "xl", gradient: false } },
  { id: "premium", name: "Premium", hint: "Preto e dourado, serifada",
    theme: { primary: "#d4af37", bg: "#0c0a09", text: "#f5f0e6", font: "serif", radius: "md", gradient: false } },
  { id: "minimal", name: "Minimalista", hint: "Branco, preto, sem enfeite",
    theme: { primary: "#111827", bg: "#ffffff", text: "#111827", font: "sans", radius: "md", gradient: false } },
  { id: "energia", name: "Energia", hint: "Laranja vibrante — varejo",
    theme: { primary: "#f97316", bg: "#1a0f0a", text: "#fff7ed", font: "sans", radius: "full", gradient: true } },
  { id: "natureza", name: "Natureza", hint: "Verde claro — bem-estar",
    theme: { primary: "#16a34a", bg: "#f0fdf4", text: "#14532d", font: "sans", radius: "xl", gradient: false } },
  { id: "beleza", name: "Beleza", hint: "Rosa suave — estética",
    theme: { primary: "#db2777", bg: "#fff1f6", text: "#500724", font: "serif", radius: "full", gradient: false } },
  { id: "tech", name: "Tech", hint: "Azul neon, fonte técnica",
    theme: { primary: "#22d3ee", bg: "#020617", text: "#e2e8f0", font: "mono", radius: "md", gradient: true } },
  { id: "imobiliaria", name: "Imobiliária", hint: "Azul-marinho sóbrio",
    theme: { primary: "#c8a35a", bg: "#0b1b33", text: "#eef2f7", font: "serif", radius: "md", gradient: true } },
];

/** O preset que bate com o tema atual (ignorando o texto do botão), se houver. */
export function matchPreset(theme: Partial<LeadFormTheme>): ThemePreset | undefined {
  return THEME_PRESETS.find((p) => (Object.keys(p.theme) as (keyof ThemePreset["theme"])[])
    .every((k) => String(p.theme[k]).toLowerCase() === String(theme[k] ?? "").toLowerCase()));
}

export const DEFAULT_SETTINGS: LeadFormSettings = {
  layout: "step",
  show_cover: true, cover_button: "Começar",
  show_progress: true, show_branding: true,
  branding_text: "Feito com 💚 pela Agência Brandcast",
  logo_size: 44,
  consent_enabled: false,
  consent_text: "Autorizo o contato e o uso dos meus dados conforme a Política de Privacidade.",
  redirect_url: "", redirect_delay: 3,
  webhook_url: "",
  meta_test_event_code: "",
  whatsapp_redirect: false, whatsapp_phone: "",
  whatsapp_message: "Olá! Acabei de preencher o formulário e quero falar com vocês.",
  whatsapp_include_answers: false,
  first_contact_enabled: false, first_contact_message: "", first_contact_delay: 30,
  first_contact_audience: "all",
  track_journey: true,
  sheets_enabled: false, sheets_url: "", sheets_tab: "Respostas", sheets_secret: "",
  use_line_pixel: false,
  notify_line_number: false,
  kind: "form",
  quiz_show_result: true, quiz_show_score: false, quiz_result_in_whatsapp: true,
  quiz_results: [],
};

/** Quiz pronto para começar: pontos por opção, faixas de resultado e a captura
 *  de contato no fim (o lead já investiu nas respostas e quer ver o resultado). */
export function quizStarter(): { title: string; headline: string; description: string;
  thank_you: string; fields: LeadFormField[]; settings: Partial<LeadFormSettings> } {
  const q = (id: string, label: string, options: string[], points: number[]): LeadFormField => ({
    id, label, type: "choice", required: true, options, placeholder: "", help: "",
    points: Object.fromEntries(options.map((o, i) => [o, points[i]])),
  });
  return {
    title: "Quiz",
    headline: "Descubra em 1 minuto qual é o seu perfil",
    description: "Responda 3 perguntas rápidas e veja o resultado na hora.",
    thank_you: "Pronto! Esse é o seu resultado. 💚",
    fields: [
      q("q1", "Qual é o seu principal objetivo hoje?", ["Resolver um problema urgente", "Melhorar o que já tenho", "Só estou pesquisando"], [10, 5, 0]),
      q("q2", "Quando você pretende começar?", ["Esta semana", "Este mês", "Ainda não sei"], [10, 5, 0]),
      q("q3", "Você já tentou resolver isso antes?", ["Sim, e não deu certo", "Sim, em parte", "Nunca tentei"], [5, 3, 0]),
      { ...emptyField(4), id: "nome", label: "Para ver o seu resultado, qual o seu nome?", type: "text" },
      { ...emptyField(5), id: "whatsapp", label: "E o seu WhatsApp?", type: "phone" },
    ],
    settings: {
      kind: "quiz", layout: "step", cover_button: "Começar o quiz",
      quiz_results: [
        { id: "r1", title: "Pronto para agir", text: "Você tem urgência e clareza — vamos conversar agora para montar o plano.", image: "", min: 18, max: null },
        { id: "r2", title: "No caminho certo", text: "Você já sabe o que quer. Falta só o próximo passo — a gente te ajuda.", image: "", min: 8, max: 17.99 },
        { id: "r3", title: "Começando a explorar", text: "Ótimo momento para entender as opções sem pressa.", image: "", min: null, max: 7.99 },
      ],
      whatsapp_message: "Olá! Fiz o quiz e quero saber mais.",
    },
  };
}

/** Igual a FIRST_CONTACT_MESSAGE do backend: vai quando o campo fica vazio. */
export const FIRST_CONTACT_MESSAGE =
  "Olá, {nome}! Recebemos o seu formulário. 😊\nSou da equipe e vou te atender por aqui. Já estou olhando as suas respostas.";

export const FIELD_TYPES: { v: LeadFormFieldType; l: string; hint: string }[] = [
  { v: "text", l: "Texto curto", hint: "Nome, cidade, empresa…" },
  { v: "textarea", l: "Texto longo", hint: "Respostas com várias linhas" },
  { v: "email", l: "E-mail", hint: "Validado e usado no lead do CRM" },
  { v: "phone", l: "Telefone/WhatsApp", hint: "Validado e usado no lead do CRM" },
  { v: "number", l: "Número", hint: "Quantidade, faturamento, idade…" },
  { v: "date", l: "Data", hint: "Seletor de data" },
  { v: "url", l: "Site/URL", hint: "Instagram, site, portfólio…" },
  { v: "choice", l: "Escolha única (botões)", hint: "Cartões grandes, 1 opção" },
  { v: "multi", l: "Múltipla seleção", hint: "Marca quantas quiser" },
  { v: "select", l: "Lista suspensa", hint: "Bom para muitas opções" },
  { v: "rating", l: "Nota (1 a 5)", hint: "Estrelas de satisfação" },
  { v: "info", l: "Conteúdo (sem resposta)", hint: "Tela que explica e prepara o lead" },
];

/** Pergunta de verdade — as telas de conteúdo ("info") não geram resposta. */
export const isQuestion = (f: LeadFormField) => f.type !== "info";

/** Mídia de uma tela de conteúdo: vídeo do YouTube/Vimeo vira player; o resto é imagem. */
export function mediaEmbed(url: string | undefined): { kind: "video" | "image"; src: string } | null {
  const u = (url || "").trim();
  if (!/^https?:\/\//i.test(u)) return null;
  const yt = /(?:youtube\.com\/(?:watch\?(?:.*&)?v=|embed\/|shorts\/)|youtu\.be\/)([\w-]{6,20})/i.exec(u);
  if (yt) return { kind: "video", src: `https://www.youtube-nocookie.com/embed/${yt[1]}` };
  const vm = /vimeo\.com\/(?:video\/)?(\d{6,12})/i.exec(u);
  if (vm) return { kind: "video", src: `https://player.vimeo.com/video/${vm[1]}` };
  return { kind: "image", src: u };
}

export const OPTION_TYPES: LeadFormFieldType[] = ["choice", "multi", "select"];

export const FONT_STACK: Record<LeadFormTheme["font"], string> = {
  sans: 'Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif',
  serif: 'ui-serif, Georgia, "Times New Roman", serif',
  mono: 'ui-monospace, "SF Mono", SFMono-Regular, Menlo, monospace',
};

export const FONT_LABEL: Record<LeadFormTheme["font"], string> = {
  sans: "Moderna (sans)", serif: "Clássica (serif)", mono: "Técnica (mono)",
};

export const RADIUS_PX: Record<LeadFormTheme["radius"], number> = {
  none: 0, md: 8, xl: 16, full: 999,
};

export const RADIUS_LABEL: Record<LeadFormTheme["radius"], string> = {
  none: "Reto", md: "Suave", xl: "Arredondado", full: "Pílula",
};

/** Fundo da página: gradiente sutil puxando a cor principal, ou cor sólida. */
export function pageBackground(theme: LeadFormTheme): string {
  if (!theme.gradient) return theme.bg;
  return `radial-gradient(120% 90% at 15% -10%, ${withAlpha(theme.primary, 0.35)} 0%, `
    + `${withAlpha(theme.primary, 0)} 55%), ${theme.bg}`;
}

/** "#8b5cf6" + 0.2 -> "rgba(139,92,246,0.2)" (aceita hex de 6 dígitos). */
export function withAlpha(hex: string, alpha: number): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || "");
  if (!m) return hex;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

/** Cor de texto legível sobre a cor principal (botões). */
export function contrastOn(hex: string): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || "");
  if (!m) return "#ffffff";
  const n = parseInt(m[1], 16);
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return lum > 0.62 ? "#101014" : "#ffffff";
}

export function emptyField(seed: number): LeadFormField {
  return {
    id: `q${seed.toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`,
    label: "", type: "text", required: true, options: [], placeholder: "", help: "",
  };
}

export function fieldPlaceholder(f: LeadFormField): string {
  if (f.placeholder) return f.placeholder;
  switch (f.type) {
    case "email": return "voce@email.com";
    case "phone": return "(31) 99999-9999";
    case "url": return "instagram.com/suamarca";
    case "number": return "0";
    case "textarea": return "Escreva aqui…";
    default: return "Digite aqui…";
  }
}

/** Erro de validação da resposta, ou "" quando está tudo certo. */
export function validateAnswer(f: LeadFormField, value: string | string[]): string {
  if (!isQuestion(f)) return "";
  const filled = Array.isArray(value) ? value.length > 0 : !!value.trim();
  if (f.required && !filled) {
    return f.type === "choice" || f.type === "multi" || f.type === "select"
      ? "Escolha uma opção para continuar." : "Este campo é obrigatório.";
  }
  if (!filled || Array.isArray(value)) return "";
  const v = value.trim();
  if (f.type === "email" && !/^\S+@\S+\.\S+$/.test(v)) return "Digite um e-mail válido.";
  if (f.type === "phone" && v.replace(/\D/g, "").length < 10) return "Digite o telefone com DDD.";
  if (f.type === "url" && !/^([a-z]+:\/\/)?[\w-]+(\.[\w-]+)+/i.test(v)) return "Digite um endereço válido.";
  if (f.type === "number" && Number.isNaN(Number(v.replace(",", ".")))) return "Digite apenas números.";
  return "";
}

// ----------------------- Logo da empresa (opcional) -----------------------
// Guardamos a logo como data URI no próprio formulário: nada de volume de
// upload no servidor e o link público carrega a marca junto com o JSON.
const LOGO_MAX_H = 240;      // altura máxima em px (retina de uma logo de 120px)
const LOGO_MAX_W = 960;
const LOGO_MAX_CHARS = 380_000;  // o backend corta em 400 mil caracteres

export async function fileToLogoDataUrl(file: File): Promise<string> {
  if (!file.type.startsWith("image/")) {
    throw new Error("Envie um arquivo de imagem (PNG, JPG, SVG ou WebP).");
  }
  if (file.size > 5 * 1024 * 1024) throw new Error("Imagem muito grande — o limite é 5 MB.");

  const dataUrl = await readAsDataUrl(file);
  if (file.type === "image/svg+xml") {
    if (dataUrl.length > LOGO_MAX_CHARS) throw new Error("SVG muito pesado — exporte em PNG.");
    return dataUrl;
  }

  const img = await loadImage(dataUrl);
  const scale = Math.min(1, LOGO_MAX_H / img.height, LOGO_MAX_W / img.width);
  const w = Math.max(1, Math.round(img.width * scale));
  const h = Math.max(1, Math.round(img.height * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w; canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    if (dataUrl.length > LOGO_MAX_CHARS) throw new Error("Imagem muito grande — reduza antes de enviar.");
    return dataUrl;
  }
  ctx.drawImage(img, 0, 0, w, h);
  // WebP mantém a transparência e sai bem menor que PNG.
  let out = canvas.toDataURL("image/webp", 0.92);
  if (!out.startsWith("data:image/webp")) out = canvas.toDataURL("image/png");
  if (out.length > LOGO_MAX_CHARS) out = canvas.toDataURL("image/webp", 0.7);
  if (out.length > LOGO_MAX_CHARS) {
    throw new Error("Não conseguimos reduzir o suficiente — use uma logo menor.");
  }
  return out;
}

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result || ""));
    fr.onerror = () => reject(new Error("Não foi possível ler o arquivo."));
    fr.readAsDataURL(file);
  });
}

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Arquivo de imagem inválido."));
    img.src = src;
  });
}
