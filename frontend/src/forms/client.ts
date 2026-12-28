// Tipos e chamadas dos formulários de captação. Os nomes seguem os do
// BrandCastERP, de onde as telas vieram, para as duas bases lerem igual.
import { request } from '../api'

export type LeadFormFieldType =
  | 'text' | 'email' | 'phone' | 'textarea' | 'number' | 'date' | 'url'
  | 'choice' | 'multi' | 'select' | 'rating'
  /** tela de conteúdo no meio da jornada: não é pergunta, não gera resposta */
  | 'info'

export interface LeadFormField {
  id: string
  label: string
  type: LeadFormFieldType
  required: boolean
  options: string[]
  /** opções que desqualificam na hora quem marcar (só perguntas de opção) */
  disqualify?: string[]
  placeholder: string
  help: string
  /** só no tipo 'info': o texto da tela de conteúdo */
  content?: string
  /** só no tipo 'info': imagem ou vídeo (YouTube/Vimeo) mostrado na tela */
  media_url?: string
  /** quiz: pontos de cada opção (não vai para a página pública) */
  points?: Record<string, number>
  /** quiz: imagem de cada opção (URL http/https) */
  images?: Record<string, string>
}

/** Resultado do quiz: vale para a faixa de pontos [min, max] (vazio = aberto). */
export interface QuizResult {
  id: string
  title: string
  text: string
  image: string
  min: number | null
  max: number | null
}

export interface LeadFormTheme {
  primary: string
  bg: string
  text: string
  button: string
  font: 'sans' | 'serif' | 'mono'
  radius: 'none' | 'md' | 'xl' | 'full'
  gradient: boolean
}

export interface LeadFormSettings {
  layout: 'step' | 'page'
  show_cover: boolean
  cover_button: string
  show_progress: boolean
  show_branding: boolean
  branding_text: string
  logo_size: number
  consent_enabled: boolean
  consent_text: string
  redirect_url: string
  redirect_delay: number
  webhook_url: string
  /** código de Test Events do Meta: preenchido, a CAPI envia o Lead como teste */
  meta_test_event_code: string
  /** ao terminar, abre o WhatsApp da linha com a mensagem pronta e o TL_ID */
  whatsapp_redirect: boolean
  whatsapp_phone: string
  whatsapp_message: string
  /** junta as respostas do formulário na mensagem pronta do WhatsApp */
  whatsapp_include_answers: boolean
  /** primeiro atendimento: a linha manda uma mensagem pro lead depois do envio */
  first_contact_enabled: boolean
  /** {nome}, {nome_completo} e {formulario}; vazio = mensagem padrão */
  first_contact_message: string
  /** segundos de espera antes de mandar (0 a 600) */
  first_contact_delay: number
  first_contact_audience: 'all' | 'qualified'
  /** carrega a tag de jornada da linha na página pública */
  track_journey: boolean
  /** Google Sheets via Apps Script: uma linha por resposta */
  sheets_enabled: boolean
  /** URL do app da Web (termina em /exec) */
  sheets_url: string
  /** aba da planilha (criada se não existir) */
  sheets_tab: string
  /** conferido pelo script — vai embutido no código que você cola na planilha */
  sheets_secret: string
  /** usa o Pixel e o token da CAPI da linha (aba Rastreamento) */
  use_line_pixel: boolean
  /** aviso de novo lead também para o número da própria linha */
  notify_line_number: boolean
  /** form = formulário comum · quiz = pontos por opção e tela de resultado */
  kind: 'form' | 'quiz'
  quiz_show_result: boolean
  quiz_show_score: boolean
  /** leva "Meu resultado: X" na mensagem pronta do WhatsApp */
  quiz_result_in_whatsapp: boolean
  quiz_results: QuizResult[]
}

export type QualOp = 'is_any' | 'is_none' | 'contains' | 'not_contains' | 'gte' | 'lte' | 'filled' | 'empty'

/** Uma regra de qualificação sobre a resposta de uma pergunta. */
export interface QualRule {
  id: string
  field_id: string
  op: QualOp
  /** opções (is_any/is_none) ou termos (contains/not_contains) */
  values: string[]
  /** referência numérica (gte/lte) */
  value: string
  /** pontos no modo "score" */
  points: number
}

export interface LeadFormQualification {
  enabled: boolean
  /** all = todas as regras · any = qualquer uma · score = soma de pontos >= min_score */
  mode: 'all' | 'any' | 'score'
  min_score: number
  rules: QualRule[]
  /** manda o evento ao Meta (CAPI + Pixel) quando qualifica */
  send_event: boolean
  event_name: string
  /** leva o card do CRM para MQL */
  move_to_mql: boolean
  /** aviso no WhatsApp só para lead qualificado */
  notify_only_qualified: boolean
  /** só o qualificado é levado ao WhatsApp da linha; o resto fica na tela final */
  whatsapp_only_qualified: boolean
  /** tela final de quem não qualificou (vazio = a mensagem de obrigado) */
  unqualified_message: string
  /** destino opcional de quem não qualificou (um conteúdo, o site…) */
  unqualified_redirect_url: string
  /** segundos na tela final antes de levar o não qualificado ao link */
  unqualified_redirect_delay: number
  /** manda uma confirmação no WhatsApp do lead que não qualificou */
  notify_lead_unqualified: boolean
  unqualified_lead_message: string
}

export interface QualSimulation {
  total: number
  qualified: number
  has_rules: boolean
  /** quantas respostas marcaram uma opção desqualificatória */
  disqualified: number
  rules: { id: string; matched: number; text: string }[]
  fields: { field_id: string; label: string; answered: number; options: { value: string; count: number; qualified: number }[] }[]
}

export interface LeadForm {
  id: number
  slug: string
  wa_number_id: number | null
  number_label: string | null
  title: string
  headline: string
  description: string
  fields: LeadFormField[]
  theme: LeadFormTheme
  settings: LeadFormSettings
  thank_you: string
  whatsapp_notify: string
  create_lead: boolean
  active: boolean
  views: number
  responses: number
  /** quem começou a preencher e não enviou */
  partials: number
  pixel_id: string
  /** nunca volta preenchido: só `capi_token__set` diz se existe */
  capi_token: string
  capi_token__set?: boolean
  logo_url: string
  qualification: LeadFormQualification
  /** respostas classificadas como qualificadas */
  qualified: number
  created_at: string | null
}

export interface LeadFormResponse {
  id: number
  answers: Record<string, string>
  contact_id: number | null
  transaction_id: string | null
  created_at: string | null
  /** null = sem critério na hora do envio */
  qualified: boolean | null
  qualified_source: 'auto' | 'manual' | null
  qualification: { score?: number; matched?: string[]; failed?: string[]; disqualified_by?: string[] }
  qualified_at: string | null
  /** evento QualifiedLead no Meta */
  ql_event_status: 'sent' | 'failed' | 'skipped' | null
  ql_event_error: string | null
  ql_event_at: string | null
  /** linha na planilha do Google Sheets */
  sheets_status: 'sent' | 'failed' | null
  sheets_error: string | null
  /** quiz: pontos somados e o resultado na hora do envio */
  quiz_score?: number | null
  quiz_result?: string | null
  /** de onde veio (UTMs da visita ou jornada do lead); só na lista de respostas */
  source?: FormResponseSource | null
}

export interface FormResponseSource {
  platform: string | null
  paid: boolean
  campaign: string | null
  adset: string | null
  ad: string | null
  ad_id: string | null
  /** ainda só o id do Meta (nome não resolvido) */
  pending: boolean
  via: 'url' | 'jornada' | null
}

/** Preenchimento abandonado: respostas até onde a pessoa chegou. */
export interface LeadFormPartial {
  id: number
  answers: Record<string, string>
  /** última pergunta alcançada (0 = a primeira) */
  step: number
  transaction_id: string | null
  created_at: string | null
  updated_at: string | null
}

export interface FormFramework {
  id: string
  name: string
  subtitle: string
  best_for: string
  watch_out: string
  stages: { key: string; name: string; goal: string }[]
  questions: number
}

export interface FormAiDraft {
  title: string
  headline: string
  description: string
  thank_you: string
  fields: LeadFormField[]
  framework: string
  framework_name: string
  /** "ia" = escrito pelo Gemini; "modelo" = veio do template do método
   *  (ou, nas perguntas em texto, da leitura por regra) */
  source: 'ia' | 'modelo'
  ai_error?: string | null
  /** tema escolhido na geração (só no navegador; o backend não devolve) */
  theme?: Partial<LeadFormTheme>
}

/** Perguntas que o usuário escreveu, uma por linha, para virar formulário. */
export interface FormTextInput {
  text: string
  number_id?: number | null
  business?: string
  tone?: string
  /** intercalar telas de conteúdo nas suas perguntas (padrão: não) */
  content_screens?: boolean
}

export interface FormAiInput {
  framework: string
  number_id?: number | null
  business?: string
  offer?: string
  audience?: string
  tone?: string
  questions?: number
  notes?: string
  /** telas de conteúdo que educam o lead entre as perguntas (padrão: sim) */
  content_screens?: boolean
}

/** Linha (cliente) dona do formulário — o "cliente" do ERP. */
export interface FormLine {
  id: number
  name: string
}

const qs = (numberId?: number) => (numberId ? `?number_id=${numberId}` : '')

export const listForms = async (numberId?: number) => ({
  forms: await request<LeadForm[]>(`/api/forms${qs(numberId)}`),
})
export const createForm = (f: Record<string, unknown>) =>
  request<LeadForm>('/api/forms', { method: 'POST', body: JSON.stringify(f) })
export const updateForm = (id: number, f: Record<string, unknown>) =>
  request<LeadForm>(`/api/forms/${id}`, { method: 'PATCH', body: JSON.stringify(f) })
export const deleteForm = (id: number) => request<void>(`/api/forms/${id}`, { method: 'DELETE' })
/** Copia para a linha escolhida, pausada e com link novo. `reset` = o que precisa configurar de novo. */
export const cloneForm = (id: number, numberId: number) =>
  request<{ form: LeadForm; reset: string[] }>(`/api/forms/${id}/clone`, {
    method: 'POST',
    body: JSON.stringify({ wa_number_id: numberId }),
  })
export const listFormFrameworks = () =>
  request<{ frameworks: FormFramework[]; min_questions: number; max_questions: number; ai_available: boolean }>(
    '/api/forms/frameworks',
  )
export const generateFormWithAi = (p: FormAiInput) =>
  request<FormAiDraft>('/api/forms/ai-generate', { method: 'POST', body: JSON.stringify(p) })
export const generateFormFromText = (p: FormTextInput) =>
  request<FormAiDraft>('/api/forms/ai-from-text', { method: 'POST', body: JSON.stringify(p) })
export const listFormResponses = async (id: number) => ({
  responses: await request<LeadFormResponse[]>(`/api/forms/${id}/responses`),
})
/** Pixel cadastrado em Rastreamento para a linha (o token nunca vem). */
export const getLinePixel = (numberId: number) =>
  request<{ pixel_id: string; token_set: boolean }>(`/api/forms/line-pixel?number_id=${numberId}`)
/** Manda o aviso de novo lead com respostas de exemplo (usa o que está na tela, mesmo sem salvar). */
export const testFormNotify = (p: { wa_number_id: number; phone: string; line_number?: boolean; title: string; fields: LeadFormField[] }) =>
  request<{ ok: boolean }>('/api/forms/test-notify', { method: 'POST', body: JSON.stringify(p) })
export const testFirstContact = (p: { wa_number_id: number; phone: string; title: string; message: string }) =>
  request<{ ok: boolean }>('/api/forms/test-first-contact', { method: 'POST', body: JSON.stringify(p) })
export const listFormPartials =(id: number) => request<LeadFormPartial[]>(`/api/forms/${id}/partials`)
export const deleteFormPartial = (id: number, partialId: number) =>
  request<void>(`/api/forms/${id}/partials/${partialId}`, { method: 'DELETE' })
export const contactFormResponses =(contactId: number) =>
  request<{ id: number; form_id: number; form_title: string; created_at: string; answers: { label: string; value: string }[] }[]>(
    `/api/forms/contact/${contactId}`,
  )
/** Classifica a resposta na mão. `null` volta para os critérios automáticos. */
export const setResponseQualification = (formId: number, responseId: number, qualified: boolean | null) =>
  request<LeadFormResponse>(`/api/forms/${formId}/responses/${responseId}/qualification`, {
    method: 'PATCH', body: JSON.stringify({ qualified }),
  })
/** Testa critérios (mesmo sem salvar) contra as respostas já recebidas. */
export const simulateQualification = (formId: number, qualification: LeadFormQualification, fields: LeadFormField[]) =>
  request<QualSimulation>(`/api/forms/${formId}/qualification/simulate`, {
    method: 'POST', body: JSON.stringify({ qualification, fields }),
  })
/** Reclassifica as respostas automáticas com os critérios salvos (sem disparar evento). */
export const reapplyQualification = (formId: number) =>
  request<{ evaluated: number; changed: number }>(`/api/forms/${formId}/qualification/reapply`, { method: 'POST' })
/** Apps Script pronto para colar na planilha, com o segredo do formulário. */
export const getSheetsScript = (secret: string) =>
  request<{ script: string }>(`/api/forms/sheets-script?secret=${encodeURIComponent(secret)}`)
/** Grava uma linha de teste com o que está na tela (mesmo sem salvar). */
export const testSheets = (p: { wa_number_id: number; url: string; secret: string; tab: string; title: string; fields: LeadFormField[] }) =>
  request<{ ok: boolean; row?: number }>('/api/forms/sheets-test', { method: 'POST', body: JSON.stringify(p) })
/** Reenvia uma resposta para a planilha. */
export const resendToSheets = (formId: number, responseId: number) =>
  request<LeadFormResponse>(`/api/forms/${formId}/responses/${responseId}/sheets`, { method: 'POST' })
