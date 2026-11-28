# Rastreador de Jornada do Lead — Web → WhatsApp

Liga a navegação do visitante no site ao lead que depois chama no WhatsApp — e recupera
de qual anúncio ele veio. O WhatsApp deixa de ser um ponto cego e passa a fazer parte da
mesma jornada de atribuição iniciada no anúncio.

```
Anúncio ──▶ Site ──▶ TL_ID ──▶ Navegação ──▶ Clique no WhatsApp ──▶ Conversa ──▶ Lead com origem
Meta·Google   click IDs   gera /     page_view,     anexa tl=<TL_ID>      Evolution   UTMs, click IDs,
·TikTok       + UTMs      recupera   serviços…      na mensagem           API         landing page
```

Implementa o *Framework de Rastreamento Web → WhatsApp* (PDF na raiz). Continua valendo
tudo que já existia: anúncio **Click to WhatsApp** com `ctwaClid`, CRM por linha, regras de
palavra-chave e o envio da conversão ao Meta — veja as seções abaixo de
[Jornada do lead](#jornada-do-lead).

O canal do WhatsApp é a **Evolution API**. Cada linha é uma instância da Evolution, com
tag do site, Pixel, token e palavras-chave próprios. Um seletor no topo define a linha.

## A tela

| Aba | O que faz |
|---|---|
| **Jornadas** | o funil (jornadas → clique no WhatsApp → lead com origem), origem por mídia, método de match e cada jornada reconstruída |
| **Atendimento** | o funil por etapa (Leads → MQL → continuaram a conversa → agendamento → comparecimento → fechamento), o tempo de resposta e a análise de atendimento com IA |
| **Formulários** | páginas de captação em `/f/{slug}` no mesmo domínio, geradas por IA (Gemini) a partir de um método de qualificação; cada resposta vira conversa no CRM da linha |
| **Tag do site** | o snippet da tag da linha, o que ela registra e o simulador de jornada inteira |
| **Conexão** | cadastra a instância (URL, apikey, nome), pareia por QR e grava o webhook |
| **Rastreamento** | Pixel + token da API de Conversões, e as regras de palavra-chave com simulador |
| **Atribuição** | por que a conversa ainda não vira campanha, o diagnóstico da base e o passo a passo pela Cloud API |
| **CRM** | as conversas daquele número, em kanban, lista ou caixa de entrada |
| **Campanhas** | disparo de mensagem de venda para os contatos do CRM da linha: filtro de audiência, teste no seu número, fila com ritmo anti-bloqueio e quem respondeu |
| **Leads** | quem chegou, com a atribuição extraída; disparo manual quando você quiser |
| **Conversões** | log de cada evento: payload que saiu, resposta do Meta, retry |
| **Admin** | prospecção no mapa, CRM, abordagem ativa, Cloud API, destinos extras e usuários (só perfil admin) |

O painel inteiro fica atrás de **login** — veja [Login e usuários](#login-e-usuários).

## Jornada do lead

### 1. A tag do site

Aba **Tag do site** → copie a linha e cole antes do `</head>` de todas as páginas:

```html
<script async src="https://seu.dominio/t/tl.js?k=CHAVE_DA_LINHA"></script>
```

A `k` é pública (vai no HTML de qualquer visitante): ela só diz de qual linha é a jornada.
O nginx do painel faz proxy de `/t/` pro backend, então a tag e o coletor saem do mesmo
domínio de `PUBLIC_BASE_URL`.

**Identificação do visitante.** Ao entrar, a tag procura um `tl` (na URL, no cookie `_tl`,
no `localStorage`, no `sessionStorage`). Existe? Reutiliza. Não existe? Gera um TL_ID
(`1790195601229_17901956838213`) e persiste nos quatro lugares, mais `window.tracklabs`.
**Nunca um ID novo por página** — isso quebraria a ligação primeira visita → páginas →
clique → conversa.

**Dados capturados** em cada evento (tabela `tracking_events`, 1 linha por evento):

| Grupo | Campos |
|---|---|
| Jornada | `transaction_id` (= TL_ID), `visitor_id`, `session_id`, `event_id`, `event_name`, `event_time` |
| Página | `page_url`, `page_path`, `page_title`, `page_referrer`, `landing_page`, `hostname` |
| UTMs | as da URL atual + **first touch** (aquisição) + **last touch** (conversão) |
| Meta | `fbclid`, `_fbp`, `_fbc` — `_fbc` só é montado quando existe um `fbclid` real |
| Google | `gclid`, `gbraid`, `wbraid`, `gad_source` |
| TikTok | `ttclid`, `_ttp` |
| GA4 | `client_id`, `session_id`, `session_number` (dos cookies `_ga` / `_ga_*`) |
| Técnico | IP e User-Agent (lidos no servidor) |

**Eventos**: `page_view`, `click_whatsapp`, `click_phone` (`tel:`), `click_email`
(`mailto:`), `click_instagram` e `form_start` / `form_submit` saem sozinhos;
`view_service` sai em página marcada com `data-tl-service="implante"`; qualquer outro com
`tracklabs.track('nome', { ... })`.

**Propagação do `tl`.** Os links internos ganham `?tl=TL_ID`. No clique num link do
WhatsApp (`wa.me`, `api.whatsapp.com` ou `window.open`), a tag registra `click_whatsapp` e
anexa a referência na mensagem pré-preenchida:

```
Olá! Quero saber mais sobre implante.

tl=1790195601229_17901956838213
```

Prefere algo discreto? `window.tracklabsConfig = { reference: 'protocol' }` antes da tag
troca o `tl=` por um protocolo curto (`Protocolo: TL-8F3K2Q`). No CRM a referência técnica
fica escondida atrás de uma etiqueta *jornada*.

### 2. A conversa chega

Quando a mensagem entra pela Evolution, o backend busca a jornada — sempre começando pelo
TL_ID — e grava no lead a origem recuperada:

| # | Método | Como | `match_score` |
|---|---|---|---|
| 1 | `transaction_id` | `tl=` na mensagem | 1.00 |
| 2 | `protocol` | protocolo curto anexado ao clique | 0.95 |
| 3 | `temporal` | um único `click_whatsapp` da linha na janela (`JOURNEY_MATCH_WINDOW_SECONDS`, 15 min) ainda sem lead | 0.75 |
| 4 | `probabilistic` | vários cliques na janela: o mais próximo da mensagem | ≤ 0.50 |
| — | `manual` | alguém ligou a conversa a um TL_ID no painel do CRM | 1.00 |

3 e 4 só valem para **conversa nova** — uma conversa antiga nunca herda o clique de outra
pessoa que acabou de chegar ao site. Clique já usado por um lead não é reaproveitado.

O lead (`contacts`) guarda só a **referência**: `transaction_id`, `visitor_id`,
`session_id`, first/last touch, `gclid`/`gbraid`/`wbraid`/`fbp`/`fbc`/`ttclid`,
`landing_page`, `page_url`, `match_method`, `match_score` e `whatsapp_arrived_at`. A jornada
completa é consultada em `tracking_events` pelo `transaction_id`. Atribuição que o lead já
tinha (o `ctwa_clid` de um anúncio, por exemplo) nunca é apagada.

### 3. Regra de atribuição

Uma visita posterior sem informações **nunca apaga** uma atribuição válida: `google / cpc`
na primeira visita e `direct / none` depois = origem mantida `google / cpc`. A regra vale na
tag (o last touch só anda com UTM ou click id na URL) e de novo no servidor, que
reconstrói first e last touch a partir dos eventos.

### 4. O que a tela responde

Aba **Jornadas** → clique numa jornada. Para cada conversa, o sistema responde as sete
perguntas do framework: quem é o visitante (TL_ID), de qual mídia veio, de qual campanha,
qual foi a página de entrada, quais páginas navegou, quando clicou no WhatsApp e qual
conversa nasceu daquele clique. No **CRM**, o painel *Dados do contato* ganhou a seção
*Jornada no site* com o mesmo resumo e a linha do tempo.

### Testar sem site nem anúncio

**Tag do site → Simular uma jornada inteira**: escolha a origem (Google Ads, Meta Ads,
TikTok, orgânico, direto) e como a conversa chega (com `tl=`, com protocolo ou sem nada).
O simulador grava 5 eventos de navegação e injeta a mensagem no mesmo caminho do webhook —
o lead aparece no CRM com a origem recuperada.

```bash
cd backend && PYTHONPATH=$PWD ./.venv/bin/python tests/test_journey.py
```

### A paleta

O painel inteiro usa a paleta do WhatsApp Web no tema escuro — a mesma da visualização de
conversas do CRM (`#0b141a`, `#111b21`, `#202c33`, `#e9edef`, `#8696a0`, verde `#25d366` e
o verde-petróleo `#005c4b` da bolha enviada). Os tokens ficam em `frontend/src/index.css`.

## Anúncio Click to WhatsApp (sem site no meio)

Quando o anúncio leva direto pro WhatsApp, não há site nem TL_ID: quem entrega a
atribuição é a mensagem crua, que a **Evolution API** repassa — e é nela que vem o
`ctwaClid`, o identificador que amarra a conversa ao anúncio. Sem ele o Meta não tem como
atribuir nada.

```
anúncio CTWA ──clique──▶ WhatsApp ──Evolution API──▶ esta plataforma ──evento──▶ Meta
                                          │                              │
                       contextInfo.externalAdReply.ctwaClid    action_source=business_messaging
                                                               user_data.ctwa_clid
```

**O disparo é a palavra-chave do atendente.** A pessoa dizer "oi" não é conversão. O que
vale é o atendente responder no chat com o termo que só aparece quando o atendimento
aconteceu de verdade — "Agradecemos a confiança", "Seu horário está confirmado". Você
cadastra esse termo, e o evento sai sozinho quando ele aparecer. Cada regra tem um
**simulador**: cole a mensagem e veja, antes de valer no chat, se dispararia e com que
valor.

## Atendimento: funil, tempo de resposta e IA

### O funil de atendimento

As etapas do CRM **são** o funil: `novo` → `mql` → `conversando` → `agendado` →
`compareceu` → `fechado` (e `perdido`, que é saída, não degrau). O funil conta pelo **marco**
de cada etapa (`mql_at`, `conversation_at`, `scheduled_at`, `attended_at`, `closed_at`), não
pela etapa atual: quem fechou conta em todas as anteriores, e quem foi perdido continua
contando até onde chegou — a tela mostra em qual degrau cada perdido parou.

| Etapa | Como o lead chega nela |
|---|---|
| **Leads MQL** | à mão, por regra de palavra-chave ou pela análise da IA |
| **Continuaram a conversa** | automático: o lead MQL voltou a responder depois do atendente. Lead não qualificado que responde não pula etapa — o sinal fica guardado e vale quando ele virar MQL |
| **Agendamento confirmado** | à mão, pela IA ou por regra — ex.: o atendente escreve “agendamento confirmado” |
| **Compareceu na clínica** | à mão, pela IA ou por regra (“obrigado pela visita”) |
| **Fechamento** | à mão (o CRM pede o **valor**, que vira a receita do funil), pela IA ou por regra |

Tudo que não é manual **só avança**: regra, IA e automático nunca rebaixam o que alguém
moveu, e nunca reabrem um lead perdido. A mudança manual pode voltar etapa (é correção) e
apaga os marcos depois da nova etapa.

**Regras que movem etapa.** Em *Rastreamento → Eventos por palavra-chave*, cada regra ganhou
*Mover o lead no funil para*. O evento pode ser *“Nenhum — só mover a etapa do funil”*: aí a
regra não manda nada ao Meta e não exige `ctwa_clid`.

A aba mostra ainda o **funil por origem** (jornada do site, anúncio, UTM, orgânico) e o
**tempo mediano até cada etapa**, contado da entrada do lead.

Na migração, as etapas antigas viram: `atendendo` → `novo` (o sinal "o atendente respondeu"
fica em `first_response_at`), `qualificado` → `mql`, `ganho` → `fechado`.

### Tempo de resposta

A unidade é a **espera**: o cliente manda uma ou várias mensagens seguidas e espera; a espera
termina na primeira mensagem do atendente. A primeira espera da conversa é a **primeira
resposta**. A tela mostra mediana (o normal), média (puxada pela madrugada) e p90, a fatia
respondida em até 5 min, as faixas de tempo, a mediana por hora do dia e por dia da semana
(fuso em `APP_TIMEZONE`, padrão `America/Sao_Paulo`) e **quem está esperando agora**. Cada
conversa do CRM mostra os mesmos números em *Atendimento e IA*.

### Análise de atendimento com IA

O **Gemini** (mesma chave e cadeia de modelos dos formulários, resposta em JSON) lê a conversa —
com a hora de cada mensagem e quanto o atendente levou para responder — e devolve: resumo,
sentimento, temperatura do lead, se é **MQL** e por quê, a **etapa sugerida**, a nota do
atendimento (0–10) e por critério (agilidade, cordialidade, clareza, entendeu a necessidade,
conduziu ao agendamento, contornou objeções), as **objeções** por categoria, pontos fortes, o
que melhorar e a **próxima ação**.

- **Chave:** `GEMINI_API_KEY` no `.env` (opcional `GEMINI_API_KEY_FALLBACK`), a mesma dos
  formulários. A tela de Atendimento mostra se está configurada.
- **Uma conversa:** botão *analisar com IA* no painel do contato do CRM.
- **Em lote:** *analisar 20 / 100 conversas* — pega só as sem análise ou com mensagem nova
  desde a última, 3 por vez, em segundo plano.
- **Etapa:** com *IA move a etapa sozinha* ligado, a sugestão avança o lead (nunca rebaixa e
  nunca marca perdido — perder lead é decisão humana). Desligado, o painel mostra um botão
  para aplicar a sugestão.
- **Visão geral:** nota média, taxa de MQL, temperatura, sentimento, nota por critério,
  objeções mais comuns e os pontos de melhoria que mais se repetem, com a lista das conversas
  da pior nota para a melhor.
- A conversa vai para o modelo como **dado**, dentro de `<conversa>` — texto do cliente não
  vira instrução. O formato da resposta (JSON schema) vai no prompt, e a resposta é limpa antes
  de gravar (nota limitada a 0–10, objeção fora do catálogo descartada).
- `GEMINI_MODEL` no `.env` troca o modelo; 503/429 num modelo cai no próximo da cadeia. Cada
  análise é uma chamada cobrada na conta do Google AI Studio.

```bash
cd backend && PYTHONPATH=$PWD ./.venv/bin/python tests/test_attendance.py
```

## Formulários de captação

Aba **Formulários**: páginas estilo Typeform publicadas em `https://seu.dominio/f/{slug}` —
o **mesmo domínio do painel**, sem login — para usar como destino das campanhas. É o mesmo
módulo do BrandCastERP, adaptado para cá: aqui o "cliente" do formulário é a **linha**.

- **Gerar com IA**: escolha um dos 11 métodos de qualificação (BANT, CHAMP, SPIN, MEDDIC,
  GPCTBA/C&I, ANUM, FAINT, NEAT, SCOTSMAN, Diagnóstico de Marketing, Captação rápida) e
  conte o negócio, a oferta e o público — o **Gemini** escreve as perguntas. Sem chave, cota
  estourada ou resposta quebrada, o botão entrega o modelo pronto do método. Nada é
  publicado sem revisão no editor.
- **Minhas perguntas** (no mesmo botão): cole as perguntas em texto, uma por linha, e o
  formulário sai configurado — tipo de cada campo (e-mail, WhatsApp, URL, número, data, nota,
  texto longo), opções de escolha única ou múltipla, obrigatórias e opcionais, título,
  subtítulo e agradecimento. Opções vão logo abaixo da pergunta com `-` na frente (ou entre
  parênteses, separadas por `/`); `(opcional)` e `(marque quantos quiser)` são entendidos;
  uma linha `Título:` vira o headline. A IA só arruma o que está escrito — não inventa nem
  remove pergunta — e, sem IA, a leitura por regra (`app/form_text.py`) faz o mesmo. Nome e
  WhatsApp entram sozinhos se faltarem.
- **Temas prontos**: 10 temas completos (cores, fonte, cantos e gradiente) — WhatsApp,
  Brandcast, Clínica, Premium, Minimalista, Energia, Natureza, Beleza, Tech, Imobiliária —
  escolhidos na geração com IA ou em *Aparência → Temas prontos* no editor, e ajustáveis depois.
- **Editor** em 6 categorias (Geral, Aparência, Perguntas, Comportamento, Notificações,
  Integrações), com busca (Ctrl+K), prévia ao vivo, 11 tipos de campo, logo, paletas, uma
  pergunta por vez ou página única, capa, consentimento LGPD e redirecionamento.
- **Cada resposta** vira conversa no **CRM da linha** (nome, telefone e e-mail saem dos tipos
  das perguntas; as respostas vão para a nota e aparecem em *Formulário respondido* no
  painel do contato), avisa a equipe no WhatsApp **pela própria instância da linha**, manda o
  `Lead` pro Meta (Pixel + Conversions API com o mesmo `event_id`) e faz POST no webhook.
- **Jornada**: com *Rastrear a jornada nesta página* ligado, a página carrega a tag da linha
  — UTMs, `gclid`/`fbclid` e TL_ID da visita — e o envio leva o TL_ID. O lead chega no CRM
  com a origem da campanha já recuperada (`match_method = transaction_id`).
- **Abrir o WhatsApp da linha ao terminar**: o lead cai na conversa com a mensagem pronta e o
  `tl=` anexado — a conversa que chega já vem ligada ao formulário. Precisa do número da linha
  (conectada) ou de um número informado no editor.
- Proteções da página pública: honeypot, limite de envios por IP, validação no servidor
  (obrigatórios, e-mail, telefone, opção fora da lista), token da CAPI e webhook nunca expostos,
  webhook bloqueado para rede interna (libere hosts em `FORM_WEBHOOK_ALLOW_HOSTS`).

A chave do Gemini fica em `GEMINI_API_KEY` no `.env` (e, opcional, `GEMINI_API_KEY_FALLBACK`).
Os modelos são tentados em cadeia (`gemini-3.6-flash` → `3.5-flash` → …): a cota gratuita é
por modelo, e 503/429 num deles cai no seguinte.

## Cada usuário vê só os clientes dele

- **Admin** vê todas as linhas (clientes), todos os formulários, todos os usuários.
- **Operação** (ex.: o Nicolas) vê só as linhas marcadas para ele em *Admin → Usuários →
  Linhas que vê*. Isso vale para tudo: seletor de linha, CRM, jornadas, atendimento, IA,
  formulários, regras, conversões e os números do topo. "Todas as linhas" para ele é "todas as
  **dele**".
- Quem cadastra uma linha nova fica dono dela automaticamente.
- Acesso por id a algo de outra linha responde **404** (não confirma que existe).
- Regra de palavra-chave "para todas as linhas" é só para admin — ela valeria na linha de
  todo mundo.

O filtro mora no login (`app/access.py`): a mesma dependência que exige usuário em todo `/api`
carrega as linhas permitidas, e cada rota filtra por elas.

```bash
cd backend && PYTHONPATH=$PWD ./.venv/bin/python tests/test_access.py
cd backend && PYTHONPATH=$PWD ./.venv/bin/python tests/test_forms.py
```

## Subir

```bash
cp .env.example .env
docker compose up --build
```

- Painel: http://localhost:3031 (abre no login)
- API: http://localhost:8040 (docs em `/docs`) — publicada só no localhost da máquina

No primeiro acesso, entre com `ADMIN_USER` / `ADMIN_PASSWORD` do `.env`.

### Na VPS

```bash
cp .env.example .env
# obrigatórios antes de expor:
#   JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))")
#   ADMIN_PASSWORD=<uma senha sua>
#   PUBLIC_BASE_URL=https://seu.dominio
docker compose up --build -d
docker compose logs -f backend      # confere que não sobrou WARNING de senha/segredo padrão
```

Só a porta `3031` (o nginx do frontend) precisa sair pra internet — ela serve o painel e
faz proxy de `/api` e `/webhook`. O backend fica em `127.0.0.1:8040`, e o Postgres, só na
rede interna do compose. Ponha um proxy com TLS (Caddy, Nginx, Traefik) na frente da 3031
e aponte `PUBLIC_BASE_URL` pro domínio HTTPS — a Evolution precisa alcançar o webhook por
HTTPS, e o token de login não deve trafegar em texto claro.

O `deploy-vps.sh` já faz essa parte: instala nginx + certbot no host, emite o certificado
Let's Encrypt de `track.agenciabrandcast.com.br` (troque com `DOMAIN=outro.dominio`, ou
desligue com `DOMAIN=`) e põe o nginx em 80/443 na frente da `3031`. A renovação é
automática (timer do certbot + reload do nginx).

```bash
CERT_EMAIL=voce@agenciabrandcast.com.br bash deploy-vps.sh
```

Na Cloudflare: registro **A** `track` → IP da VPS (pode ficar com a nuvem laranja) e
**SSL/TLS → Full (strict)**. No firewall da VPS, abra **80** e **443**.

Depois de subir: entre no painel, vá em **Admin → Usuários**, crie a conta de cada pessoa
e troque a senha do admin inicial.

### Deploy automático (GitHub Actions)

Cada push na `main` dispara `.github/workflows/deploy.yml`: roda os testes do backend e o
build do frontend e, se tudo passar, entra na VPS por SSH, faz `git pull --ff-only` e roda o
`deploy-vps.sh`. Código quebrado para nos testes e não chega na VPS. Acompanhe em
**Actions** no GitHub; dá para rodar na mão em *Actions → Deploy na VPS → Run workflow*.

Segredos do repositório (*Settings → Secrets and variables → Actions*): `VPS_HOST`,
`VPS_USER`, `VPS_SSH_KEY` (chave privada só do deploy, autorizada no
`~/.ssh/authorized_keys` da VPS) e `VPS_KNOWN_HOSTS` (`ssh-keyscan -t ed25519 <ip>`).
A pasta padrão na VPS é `/root/TrackWhatsapp` (mude com a variável `VPS_APP_DIR`).
Não edite código direto na VPS: o `--ff-only` faz o deploy parar em vez de misturar.

### Sem docker

```bash
# backend (precisa de Python 3.11+ — o código usa `str | None` em anotações avaliadas em runtime)
cd backend && python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --reload --port 8040

# frontend
cd frontend && npm install && npm run dev
```

## Conectar a Evolution API

A Evolution precisa alcançar esta aplicação — mas **não necessariamente pela internet**.

Com a Evolution no mesmo Docker (é o caso do `docker-compose.yml` daqui, que entra na rede
`evolution-net`), a entrega vai pelo endereço interno e pronto:

```bash
EVOLUTION_CALLBACK_BASE_URL=http://backend:8000   # já vem assim no .env.example
```

Esse é o caminho recomendado, inclusive em produção: não depende de DNS, de TLS, de proxy
nem de túnel. `PUBLIC_BASE_URL` continua existindo para o que é público de verdade (o link
que o painel mostra e a Cloud API da Meta, que só entrega em HTTPS).

Só use um túnel quando a Evolution rodar **fora** desta máquina:

```bash
ngrok http 3031          # o frontend faz proxy de /webhook e /api pro backend
```

Aí deixe `EVOLUTION_CALLBACK_BASE_URL` vazio e ponha o host do ngrok em `PUBLIC_BASE_URL`.
Atenção: túnel que cai leva o rastreio junto, e o sintoma é mudo — a Evolution acumula erro
de entrega do lado dela e aqui simplesmente não chega mensagem nova. A aba **Conexão** mostra
os últimos webhooks recebidos justamente pra esse diagnóstico; vazio ali com a linha conectada
significa que a entrega não está chegando.

Aba **Conexão** → *Adicionar linha*:

| Campo | O que é |
|---|---|
| Nome da linha | como você reconhece o cliente no seletor do topo |
| Instância | o nome exato da instância na sua Evolution (`/instance/fetchInstances`) |
| URL da Evolution API | `https://evo.seudominio.com` |
| apikey | o header `apikey` — a chave global ou a da instância |

Depois, nos botões da linha:

1. **Conectar (QR)** — se a instância ainda não estiver pareada.
2. **Configurar webhook** — grava a URL desta linha na instância. **Sem isso nada é
   rastreado.** Os eventos assinados são `MESSAGES_UPSERT`, `SEND_MESSAGE`,
   `MESSAGES_UPDATE` e `CONNECTION_UPDATE`.
3. **Verificar status** — confere o pareamento e se o webhook aponta pra cá.

A URL do webhook termina com um **token secreto por linha**. É ele que autentica o POST:
sem o token certo, a requisição é recusada com 401. Trate essa URL como senha; se ela
vazar, edite a linha e gere outro token.

Existe também uma URL única (`/webhook/evolution`), roteada pelo campo `instance` do
payload e autenticada pela `apikey` que a própria Evolution manda no corpo. Serve para
quem prefere apontar todas as instâncias para o mesmo endereço.

## Pixel e token

Aba **Rastreamento** → *Meta — Pixel e token da API*, por linha:

| Campo | Onde achar |
|---|---|
| Pixel / Dataset ID | Events Manager → sua fonte de dados → Configurações |
| Token da API de Conversões | Events Manager → Configurações → Gerar token de acesso |
| Test Event Code | Events Manager → Test Events (usado só nas regras marcadas como teste) |
| WhatsApp Business Account ID (WABA) | Business Manager → Configurações do negócio → Contas → Contas do WhatsApp. **Obrigatório**: sem ele o Meta recusa o evento (code 100 / subcode 2804116). Page ID não serve — no canal WhatsApp ele é ignorado |

O evento sai assim:

```json
{
  "event_name": "Lead",
  "action_source": "business_messaging",
  "messaging_channel": "whatsapp",
  "user_data": {
    "ctwa_clid": "...",
    "whatsapp_business_account_id": "<WABA ID>",
    "ph": ["<sha256 do telefone>"]
  },
  "custom_data": { "value": 1250.0, "currency": "BRL" }
}
```

O `ctwa_clid` vai **em claro** (é assim que o Meta espera); telefone e e-mail vão em
SHA-256.

## Conexão com o Facebook (OAuth)

Em vez de colar Pixel e tokens, cada linha pode **conectar o Facebook**: aba
**Rastreamento** → *Conexão com o Facebook* → **Conectar com Facebook**. Depois de
autorizar, escolha a conta de anúncios, o Pixel e a Página.

| Escolha | Vira |
|---|---|
| Conta de anúncios | `meta_ads_token` da linha (nome de campanha e objetivo no CRM) |
| Pixel | `meta_dataset_id` + `meta_capi_token` da linha. Um token **colado à mão** (usuário do sistema) é mantido: ele não expira e tem prioridade |
| Página | inscrição do app no webhook `leadgen`: cada lead do formulário nativo (Lead Ads) vira conversa no CRM da linha, com o anúncio em `source_id`. O botão **Importar leads** relê os formulários da Página |

O token de usuário dura ~60 dias; o card avisa 7 dias antes e o botão **Reconectar**
renova sem perder o que foi escolhido. Desconectar tira da linha só os tokens que
vieram da conexão.

**Entrar com Facebook.** Cada usuário vincula o próprio Facebook em *Minha conta →
Vincular Facebook*; depois disso o botão da tela de login funciona para ele. O login
nunca cria usuário: Facebook sem vínculo é recusado.

### Configurar o app na Meta

1. developers.facebook.com → **Criar app** → tipo *Empresa*, ligado ao seu Business Manager.
2. Produto **Login do Facebook para Empresas** → em *URIs de redirecionamento do OAuth
   válidos*, cadastre `<PUBLIC_BASE_URL>/api/meta/oauth/callback` (exige https fora do localhost).
3. *Configurações → Básico* → copie ID e Chave secreta para `META_APP_ID` e `META_APP_SECRET`.
4. Lead Ads em tempo real: produto **Webhooks** → objeto *Page* → campo `leadgen`, URL
   `<PUBLIC_BASE_URL>/webhook/meta` e o texto de `META_WEBHOOK_VERIFY_TOKEN`.
5. Para conectar contas de **outras pessoas** (clientes fora do seu Business Manager), o app
   precisa de *Acesso avançado* às permissões na Análise do app: `ads_read`, `ads_management`,
   `business_management`, `pages_show_list`, `pages_read_engagement`, `pages_manage_metadata`,
   `pages_manage_ads` e `leads_retrieval`. Em modo de desenvolvimento só funciona para quem
   tem função no app.

Um app só serve para todas as linhas e todos os clientes: o que muda por linha é a conta de
anúncios, o Pixel e a Página escolhidos na conexão. `META_APP_ID`, `META_APP_SECRET` e
`META_WEBHOOK_VERIFY_TOKEN` ficam **só no `.env`** (fora do git), nunca aqui. O backend só lê
o `.env` ao subir: mudou, reinicie.

### App que já existe: onde achar cada dado

Os nomes dos menus mudam com frequência no painel da Meta; o caminho abaixo é o de referência.

| Dado | Onde fica (developers.facebook.com/apps → o app) |
|---|---|
| ID do app (`META_APP_ID`) | topo da página, ao lado do nome; ou *Configurações do app → Básico* |
| Chave secreta (`META_APP_SECRET`) | *Configurações do app → Básico → Chave secreta → Mostrar* (pede a senha) |
| Tipo do app | mesma tela; precisa ser **Empresa** para as permissões de anúncio e Lead Ads |
| URI de redirecionamento | app antigo: *Produtos → Login do Facebook (para Empresas) → Configurações*. App novo: *Casos de uso → Personalizar → Configurações*. Campo *URIs de redirecionamento do OAuth válidos* |
| Webhook de leads | *Webhooks* → objeto **Page** → URL de callback e campo `leadgen` assinado. O token de verificação não aparece depois de salvo: se esqueceu, gere outro no `.env` e use *Editar assinatura* |
| Permissões aprovadas | *Análise do app → Permissões e recursos* |
| Modo (Desenvolvimento / Ao vivo) | botão no topo da página |
| Quem pode testar | *Funções do app → Funções* |

Com o ngrok, a URI e o webhook usam o domínio do `PUBLIC_BASE_URL` (ex.:
`https://<dominio-ngrok>/api/meta/oauth/callback` e `https://<dominio-ngrok>/webhook/meta`).
Ao ir para o domínio definitivo, troque o `PUBLIC_BASE_URL` e recadastre os dois.

### O que dá com o seu acesso e o que depende do cliente

**Só você (dono do app):** ID e chave no `.env`, URI de redirecionamento, webhook `leadgen`,
pedido de Análise do app, vincular o próprio Facebook para o login.

**Caminho 1, recomendado: o cliente compartilha os ativos com o seu Business Manager.** No BM
dele: *Configurações do negócio → Parceiros → Adicionar parceiro* → ID do **seu** BM → libera
a conta de anúncios, o Pixel (conjunto de dados) e a Página (com permissão de **Leads**). Ele
faz isso uma vez, sem passar senha. Daí em diante você clica **Conectar com Facebook** na linha
dele com o **seu** Facebook, e os ativos dele já aparecem nas suas listas. Não precisa de
Análise do app (você tem função no app), e dá para usar um token de usuário do sistema do seu
BM, que não expira.

**Caminho 2: o cliente conecta com o Facebook dele.** Só funciona se o app passou pela Análise
do app com Acesso avançado, ou se o cliente for adicionado como testador em *Funções do app*
(serve para um ou dois, não escala). Quem conecta precisa ser admin da conta de anúncios, do
Pixel e da Página.

**Sempre depende do cliente:** liberar leads da Página dele (pelo compartilhamento ou pela
autorização; se a Página tiver uma "Ferramenta de CRM" restringindo leads, ele libera o app
lá também) e o **WABA ID**, se o WhatsApp Business estiver no BM dele.

## Eventos por palavra-chave

Aba **Rastreamento** → *Eventos de conversão por palavra-chave*. Cada regra tem:

| Campo | O que faz |
|---|---|
| **Evento** | `Lead`, `Schedule`, `Purchase`… (os eventos padrão do Meta) |
| **Palavra-chave** | o termo que precisa aparecer na mensagem |
| **Ampla / Exata** | *Ampla*: todas as palavras aparecem, em qualquer ordem. *Exata*: a frase inteira aparece na mesma ordem. As duas ignoram acento, maiúscula e pontuação |
| **Valor** | *Sem valor*, *Valor fixo*, ou *Extrair da mensagem* (lê o `R$ 1.250,00` que o atendente escreveu) |
| **Quem escreve** | o atendente (padrão), o cliente, ou qualquer um dos dois |
| **Só com `ctwa_clid`** | ligado por padrão: evento sem atribuição não serve pra campanha nenhuma |
| **Um disparo por lead** | ligado por padrão: o atendente repetir a frase não vira duas conversões |
| **Modo teste** | usa o Test Event Code — aparece em *Test Events* e não afeta a otimização |

### O simulador

Cole no campo *Simular mensagem enviada* o que o atendente escreveria. O veredito vem
na hora: **dispararia** (com o valor que sairia) ou **não dispararia** (com o motivo).

O simulador chama a **mesma função** que o webhook usa para decidir o disparo real — não
existe uma segunda implementação "aproximada" no frontend. Se ele disse que dispara,
dispara.

Exemplos com a regra `Agradecemos a confiança`, modo *Exata*, valor *Extrair*:

| Mensagem do atendente | Resultado |
|---|---|
| `Agradecemos a confiança! Ficou R$ 1.250,00` | dispara `Lead` com R$ 1.250,00 |
| `agradecemos a confianca, ficou 250,00` | dispara `Lead` com R$ 250,00 |
| `Agradecemos, de verdade, a confiança` | não dispara (no modo *Exata* a frase precisa ser contígua) |
| `Obrigado pela confiança` | não dispara |

Números que são hora ou data (`às 15:30`, `dia 12`) são ignorados na extração de valor.

## CRM de cada número

Aba **CRM**, sempre da linha selecionada no topo: as conversas de um cliente nunca
aparecem na base de outro.

O registro do CRM **é a própria conversa** — não há uma tabela de "card" paralela que
pudesse divergir do que aconteceu no chat. Na mesma lista convivem:

- quem chegou pelo anúncio (com `ctwa_clid`, marcado como **anúncio**);
- quem mandou mensagem por conta própria depois de a instância ser conectada;
- quem já estava na agenda do número, trazido pelo botão **Sincronizar** (marcado como
  **da agenda**).

### Sincronizar

O botão puxa da instância, em duas chamadas, a agenda (`/chat/findContacts`) e as
conversas (`/chat/findChats`) — e guarda a última mensagem de cada conversa, então o
chat já abre com conteúdo. Grupo, status e newsletter são descartados.

As duas chamadas são independentes: se a Evolution recusar as conversas (é o que
acontece quando ela roda **sem banco**, `DATABASE_ENABLED=false`), a agenda sozinha já
povoa o CRM e a tela avisa o que falhou.

O histórico completo de uma conversa vem **sob demanda**, no botão *puxar histórico*
dentro do chat (`/chat/findMessages`). Puxar isso para todo mundo de uma vez seria lento
e quase todo descartado.

⚠️ **Histórico importado não dispara regra de palavra-chave.** As regras marcam o momento
em que o atendimento acontece; reprocessar meses de conversa antiga mandaria uma enxurrada
de eventos falsos para o Meta.

### As três visualizações

Mesmos dados, mesmos endpoints — muda o que cada uma coloca na frente:

| Visualização | Para quê |
|---|---|
| **Conversas** | a cara do WhatsApp Web: lista à esquerda, conversa em bolhas, Enter envia, e "Dados do contato" ao lado — bom para atender |
| **Kanban** | mover a conversa entre `Novo` → `Atendendo` → `Qualificado` → `Ganho`/`Perdido` arrastando o card; cada card leva a etiqueta de origem |
| **Lista** | tabela com busca e filtros, com o detalhe ao lado — bom para varrer volume |

Em qualquer uma, clicar abre o mesmo painel: etapa, **de onde veio**, disparo de
conversão, nota interna, conversa e caixa de resposta.

### De onde o lead veio

Toda conversa ganha uma etiqueta de origem, montada nesta ordem:

| Canal | Como é reconhecido |
|---|---|
| **Instagram Ads / Facebook Ads** | bloco Click to WhatsApp (`ctwaClid`, `sourceId`). O app sai de `sourceApp` / `entryPointConversionApp`, ou do link do anúncio |
| **Google Ads** | `gclid` / `wbraid` / `gbraid`, ou `utm_source=google` |
| **UTM / link** | UTMs na url de origem ou no texto pré-preenchido pela landing page |
| **Orgânico / Agenda** | sem nada disso — falou sozinho, ou veio do *Sincronizar* |

O WhatsApp só entrega o **ID do anúncio**. Nome da campanha, conjunto e **objetivo**
vêm da Marketing API (`GET /{ad_id}?fields=campaign{objective}…`) e ficam em cache na
tabela `ad_campaigns`. Para isso a linha precisa de um **token com `ads_read`**
(*Rastreamento → Meta → Token de anúncios*; em branco, tenta o token da CAPI). A consulta
roda em segundo plano quando o lead chega e ao abrir a conversa; erro (token sem
permissão, anúncio apagado) só é tentado de novo depois de 1h ou pelo botão *buscar
campanhas no Meta*. Sem token, dá para **preencher a campanha à mão** por anúncio — o
manual nunca é sobrescrito pela consulta.

O topo do CRM mostra **leads por origem/campanha** (com conversões e ganhos), e clicar
num deles filtra a tela.

### Disparo pelo objetivo da campanha

O disparo manual começa em **"Pelo objetivo da campanha"**: o backend troca o evento
pelo que o objetivo pede, na hora do envio.

| Objetivo | Evento padrão |
|---|---|
| Cadastros (`OUTCOME_LEADS`) | `Lead` |
| Vendas (`OUTCOME_SALES`) | `Purchase` |
| Engajamento / Tráfego / Reconhecimento | `Contact` |
| Promoção do app | `CompleteRegistration` |

Cada linha pode trocar esse mapa em *Rastreamento → Evento pelo objetivo da campanha*.
Lead sem campanha conhecida usa o evento padrão da linha. As **regras de palavra-chave**
também aceitam o evento *"Pelo objetivo da campanha"*: a mesma frase do atendente dispara
`Lead` num lead de campanha de Cadastros e `Purchase` num de Vendas.

A busca cobre nome, telefone, nota **e o texto das mensagens** da conversa.

### Etapas

`novo` → `atendendo` → `qualificado` → `ganho` / `perdido`

`atendendo` é automático: quando o atendente responde uma conversa que está em `novo`,
o card avança sozinho. Etapa movida à mão nunca é rebaixada pelo automático.

### Responder pelo CRM

A caixa de resposta manda a mensagem pela Evolution. A mensagem **não** é gravada no ato:
a Evolution devolve o evento `SEND_MESSAGE` no webhook, e é por lá que ela entra — junto
com a avaliação das regras de palavra-chave. Ou seja, responder pelo CRM com o termo
configurado dispara o evento igual a responder pelo celular. Gravar dos dois lados
duplicaria conversa e disparo.

### Ver o payload de uma mensagem

Na conversa (CRM ou Leads), cada mensagem tem **payload** ao lado da hora. Ele abre o que
chegou de verdade naquela mensagem, em duas camadas:

- **mensagem (objeto cru)** — o objeto do WhatsApp: `key`, `message`, `messageTimestamp` e
  o `contextInfo.externalAdReply` com o `ctwaClid`. É aqui que se vê, sem adivinhar, se um
  lead veio sem atribuição porque o anúncio não mandou o bloco;
- **POST do webhook** — o corpo inteiro que a Evolution entregou, com envelope (`event`,
  `instance`, `date_time`), o lote todo e o resumo do que o sistema fez com ele.

Cada mensagem guarda de qual POST ela veio (`messages.webhook_log_id`), então o payload
mostrado é o daquela mensagem, não o último que chegou. Os dois blocos têm **copiar**.

A busca é sob demanda (`GET /api/crm/messages/{id}/payload`): mensagem com anexo carrega
miniatura em base64, e isso não pode viajar junto com a conversa inteira.

Mensagem trazida pelo *puxar histórico* não tem POST — ela foi buscada na Evolution, não
entregue por ela; nesse caso só o objeto cru existe. O mesmo vale para o que já estava no
banco antes desta tela. Para o fluxo bruto de tudo que entra, independente de conversa, a
aba **Conexão** (e a lista de linhas) continua mostrando *Últimos webhooks recebidos*.

## CRM da Cloud API

Aba **CRM Cloud API**, no menu logo abaixo do CRM. É o CRM das linhas conectadas pela API
oficial da Meta (cadastradas em *Conexão → Cloud API*). Fica separado do CRM da Evolution de
propósito, porque a Cloud API tem menos recursos. O seletor de linha do topo da tela lista só
linhas da Evolution, então a aba tem o seu próprio seletor, que lista só linhas Cloud e nunca
mostra "todas" (isso misturaria as conversas da Evolution).

**O que funciona igual ao CRM da Evolution** (mesmos endpoints e componentes):

- Conversas, Kanban e Lista, com busca, filtros e atualização ao vivo;
- **de onde veio**: canal (Meta Ads, Google, UTM, orgânico), campanha, ctwa_clid, UTMs, jornada
  no site e o resumo *Leads por origem*;
- etapa do funil, nota interna e disparo de conversão pelo objetivo da campanha.

**O que fica de fora:** responder pelo CRM, *puxar histórico* e *Sincronizar* (agenda). A Meta
só entrega pelo webhook o que o **cliente** manda; a resposta do atendente, enviada pela
plataforma do número, não volta para cá. A tela avisa isso.

**Como a origem chega.** O webhook da Cloud API (`app/ingest.py`) passou a fazer o mesmo que
o da Evolution para o CRM, a cada mensagem do cliente:

- preenche a última mensagem, as não lidas e o funil (`last_message_*`, `unread_count`);
- liga o lead à jornada do site pelo `tl=`/protocolo da mensagem (`journey.attach_journey`).
  É daí que vem a UTM de quem chegou pelo site;
- lê o `referral` do anúncio (ctwa_clid) e UTM escrita na própria mensagem;
- consulta a campanha do anúncio em segundo plano, se a linha tiver token de anúncios.

As conversas que já existiam antes disso ganham a última mensagem na migração de startup
(`_cloud_last_message` em `app/migrations.py`). A migração é idempotente e só mexe em linhas Cloud.

Teste: `cd backend && ./.venv/bin/python tests/test_cloud_crm.py`.

**Ainda não feito (próximos passos possíveis):**

- regras de palavra-chave e o disparo automático no primeiro contato ainda **não** rodam para
  mensagens da Cloud API (hoje só na Evolution);
- responder pelo CRM pela Cloud API, só dentro da janela de 24h da Meta (fora dela, só com
  template aprovado);
- a jornada é ligada só nas mensagens novas: lead antigo da Cloud que mandou `tl=` antes desta
  versão não é religado sozinho.

## Campanhas de disparo (vendas)

Aba **Campanhas** — manda uma mensagem de venda para quem **já está no CRM da linha**.
Qualquer usuário usa, mas só nas linhas dele.

```
filtro de audiência ──▶ teste no seu número ──▶ criar ──▶ fila (1 por vez) ──▶ quem respondeu
etapa · origem ·          texto já preenchido     audiência   intervalo + variação,
dias sem falar            com variáveis           congelada   janela de horário, cap/dia
```

**Mensagem.** `{primeiro_nome}`, `{nome}` e `{telefone}` são trocados por contato (nome vazio
não deixa `Oi , tudo bem?`). `{Oi|Olá|E aí}` é spintax: cada pessoa recebe uma variação —
texto idêntico em massa é o que mais chama atenção do WhatsApp. *Ver 3 variações* mostra
como vai chegar; **Enviar teste** manda na hora para o seu número, sem gravar na campanha.

**Audiência.** Etapa do funil, origem do lead (Meta Ads, Google, UTM, orgânico, agenda),
*sem falar há N dias* (reativação), *falou nos últimos N dias* (lead quente) e *não repetir
em N dias* (já recebeu outra campanha). Ficam sempre de fora: descadastrados e conversa sem
destino. A audiência é **congelada** na criação: mexer no CRM depois não muda quem recebe.

**Envio.** Um worker em background envia um por vez, por linha: intervalo mínimo (piso de 5s)
\+ sorteio de alguns segundos a mais, limite diário por linha (conta as últimas 24h) e janela
de horário no fuso `BROADCAST_TZ` (padrão `America/Sao_Paulo`). Fora da janela ou no limite,
a fila espera — não descarta. O texto é sorteado na hora do envio e o request vai pro banco
antes de sair. Três falhas seguidas **pausam** a campanha (quase sempre é a linha que caiu);
*Reenviar falhas* devolve pra fila. Backend reiniciado com campanha rodando retoma sozinho.

**Descadastro.** Mensagem do cliente que é só `SAIR`, `PARAR`, `STOP`, `CANCELAR`, `não quero
mais`… marca `contacts.opted_out_at` e nenhuma campanha inclui de novo. O rodapé *"Responda
SAIR para não receber mais"* vem ligado por padrão.

**Resultado.** Por campanha: enviadas, na fila, falhas, puladas e **responderam** (o contato
escreveu depois de receber). No detalhe, cada envio com o texto final, request e response.

**Canal.**

| Linha | Como sai | Observação |
|---|---|---|
| Evolution | texto livre | não é API oficial: base fria, ritmo rápido e texto repetido levam a bloqueio do número |
| Cloud API | template aprovado (categoria Marketing) | oficial, sem risco de ban; a Meta cobra por conversa de marketing |

Teste: `cd backend && ./.venv/bin/python tests/test_broadcasts.py`.

## Testar sem gastar clique em anúncio

Aba **Leads** → *Simular lead*. Injeta um payload idêntico ao da Evolution, com
`contextInfo.externalAdReply.ctwaClid` preenchido — o lead aparece na lista com a
atribuição extraída, pronto para as regras valerem em cima dele.

No detalhe do lead:

- **Ver payload** monta o JSON sem enviar nada.
- **Disparar conversão** envia de verdade e grava request + response.
- **Modo teste** manda o `test_event_code`.

A aba **Conversões** mostra o log completo, marcando o que veio de palavra-chave, e tem
retry por destino que falhou.

## Login e usuários

O painel abre numa tela de login. Sem sessão válida, **todo** `/api` responde 401 — só
`/api/health`, `/api/auth/login` e os `/webhook/*` respondem sem token (esses últimos se
autenticam sozinhos, pelo token na URL ou pela assinatura do payload).

**Como funciona.** O login devolve dois JWT assinados em HS256: um *access* curto (1h por
padrão), que vai em `Authorization: Bearer` a cada chamada, e um *refresh* longo (7 dias),
que o painel usa sozinho para renovar o access sem pedir a senha de novo. A senha nunca é
guardada: vai para o banco como PBKDF2-SHA256 com salt por usuário. Todo token carrega
uma marca da senha atual — **trocar a senha derruba na hora toda sessão emitida antes**,
inclusive a de quem tivesse copiado o token. Desativar ou apagar alguém também vale na
hora: o usuário é revalidado no banco a cada requisição, não só quando o token expira.

**Dois perfis:**

| Perfil | Vê |
|---|---|
| `operação` | Conexão, Rastreamento, CRM da linha, Leads e Conversões |
| `admin` | tudo isso mais a aba **Admin** |

A aba **Admin** guarda o que saiu da tela principal, e continua inteiro:

- **Prospecção** — varredura de potenciais clientes no Google Maps por raio (Apify)
- **CRM** — o funil dos prospects e a abordagem ativa no WhatsApp
- **Cloud API** — o canal oficial da Meta, para quem já usava a versão anterior
- **Destinos** — Google Ads (conversões offline) e webhook genérico
- **Manual** — o passo a passo com checklist de configuração
- **Usuários** — quem entra no painel: criar, trocar perfil, desativar, redefinir senha

A proteção mora no `include_router` do backend: qualquer rota nova já nasce fechada, sem
depender de alguém lembrar de decorar a função. O último administrador ativo não pode ser
rebaixado, desativado nem apagado — senão ninguém mais entra no cadastro.

**Primeiro acesso.** Base sem nenhum usuário ganha um admin com `ADMIN_USER` /
`ADMIN_PASSWORD` do `.env` (padrão `gabriel` / `gabriel123`). Depois disso o cadastro vive
no painel, e essas duas variáveis não valem mais nada. Cada um troca a própria senha pelo
botão **senha** no topo; um admin redefine a de outra pessoa em **Admin → Usuários**.

⚠️ **Antes de expor na internet**, defina no `.env`:

```bash
JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))")
ADMIN_PASSWORD=<uma senha sua>
```

`JWT_SECRET` é a chave que assina os tokens. Em branco, é sorteada a cada subida do
backend: seguro, mas todo mundo cai do login no restart (e o token de um worker não vale
no outro). Com a senha padrão em uso, o backend registra um `WARNING` no log — o
`gabriel123` está aqui no README, ou seja, é público.

O login tem trava de força bruta por IP + usuário (`LOGIN_MAX_FAILS`, 8 tentativas em
`LOGIN_FAIL_WINDOW_SECONDS`, 300s), e responde a mesma mensagem para usuário inexistente,
senha errada e conta desativada.

Bateria de fumaça do login (SQLite descartável, sem docker e sem rede):

```bash
cd backend && PYTHONPATH=$PWD ./.venv/bin/python tests/test_auth.py
```

### Prospecção ativa (varredura por raio)

```
endereço ──geocode──▶ lat/lng + raio ──Apify──▶ Google Maps ──▶ prospects no CRM
                                                                      │
                                                        abordagem no WhatsApp
                                                                      │
                                              resposta ──▶ Lead ──▶ conversão
```

Digite um endereço (o geocoder é o Nominatim/OpenStreetMap, sem chave), escolha o raio e
os termos de busca. A área vai para o actor `compass/crawler-google-places` como um
GeoJSON:

```json
{ "type": "Point", "coordinates": [-46.651918, -23.5648865], "radiusKm": 2 }
```

O Google raciocina por *viewport*, não por raio exato — então o import recalcula a
distância de cada lugar com haversine e descarta o que passou do raio (com 10% de folga
na borda).

| Etapa do import | Detalhe |
|---|---|
| Normaliza o telefone | `+55 11 3229-1681` → `+551132291681`; sem DDI, assume Brasil pelo DDD |
| Classifica | **celular** vs **fixo** — mandar mensagem para fixo queima cota e reputação |
| Deduplica | por `place_id` e por telefone canônico, atravessando varreduras |
| Descarta | fechado permanentemente, ou fora do raio pedido |

**Custo.** O Apify cobra por lugar encontrado. A varredura de 8 lugares que validou esse
fluxo custou US$ 0,04. Use *Quantidade por termo* como trava de gasto.

O token do Apify fica em *Prospecção → Conta Apify → configurar* (Console do Apify →
Settings → Integrations → API token), ou em `APIFY_TOKEN` no `.env`.

### Abordagem ativa

Aba **CRM**: filtre (só celular, por varredura, por etapa), selecione e dispare.

O disparo entra numa **fila** com intervalo configurável entre envios e limite diário. O
worker roda em background e retoma sozinho se o backend reiniciar. Cada tentativa grava
request e response crus.

Numa linha da **Evolution** o envio é texto livre — não há template aprovado nem janela
de 24h. Numa linha da **Cloud API**, mensagem fria só entrega por template aprovado pela
Meta (a aba lista os templates do WABA e marca quais estão aprovados); texto livre só
funciona dentro da janela de 24h. Isso é regra da Meta, não limitação daqui.

No texto e nas variáveis do template dá pra usar `{nome}`, `{categoria}` e `{cidade}` —
cada envio é preenchido com os dados daquele prospect.

Trava de segurança: `outreach_enabled` começa **desligado**.

### Como a resposta fecha o ciclo

Quando o prospect responde, o webhook chega e o ingest liga a mensagem ao registro do
CRM: o prospect ganha `contact_id`, vira etapa **Respondeu**, e aparece em Leads pronto
para o evento.

O match não é por igualdade de string: no Brasil o número costuma vir **sem o nono
dígito** de um lado e **com** do outro. `phones.match_key` gera uma chave canônica sem o
nono dígito e é por ela que os dois lados se reconhecem.

Etapas: `novo` → `contatado` → `respondeu` → `qualificado` → `ganho` / `perdido`.
`contatado` é automático no envio; `respondeu`, na resposta. Mover à mão nunca é
rebaixado pelo automático.

## Estrutura

```
backend/app/
  __init__.py             carrega o .env antes de qualquer submodulo
  access.py               quem vê o quê: linhas permitidas por usuário (admin vê todas)
  forms.py                formulários: validação, resposta -> lead no CRM, jornada, avisos
  form_ai.py              métodos de qualificação + geração das perguntas com o Gemini
  funnel.py               funil de atendimento: ordem, marcos e "automático só avança"
  attendance.py           tempo de resposta (esperas, mediana, faixas, por hora)
  ai_analysis.py          análise da conversa com o Gemini (JSON) e o agregado
  journey.py              jornada do lead: TL_ID, first/last touch, match da conversa
                          (transaction_id -> protocolo -> temporal) e o resumo da jornada
  static/tl.js            a tag do site (servida em /t/tl.js com a chave da linha)
  main.py                 app, /api/health, /api/stats e o include dos routers
                          (é aqui que cada grupo ganha a dependência de login/admin)
  auth.py                 hash de senha, emissão/validação de JWT e as dependências
                          require_user / require_admin
  evolution_ingest.py     webhook da Evolution -> lead com atribuição -> regra -> evento
  crm.py                  traz agenda, conversas e histórico da instância pro CRM da linha
  broadcasts.py           campanhas de disparo: audiência, spintax/variáveis, descadastro e a fila
  ingest.py               mesmo caminho para o payload da Cloud API (canal legado)
  firing.py               criação + envio de um evento: o caminho único de disparo
  campaigns.py            de onde o lead veio: anúncio -> campanha -> objetivo -> evento
  tracking.py             extração de ctwa_clid / gclid / wbraid / UTMs
  phones.py               E.164, celular vs fixo, chave canônica do nono dígito
  settings_store.py       config env + override no banco, com mascaramento de segredo
  numbers.py              resolve a linha em jogo e funde credenciais + overrides no
                          formato de config que o resto do sistema já consumia
  models.py               users, wa_numbers, keyword_rules, contacts (é também o card do
                          CRM), messages, conversions, dispatches, webhook_logs,
                          prospects, prospect_searches, outreaches
  migrations.py           ALTER TABLE idempotente rodado no startup
  routers/
    collect.py            publico: /t/tl.js e /t/collect (eventos da tag, sem login)
    forms.py              formulários (painel por linha) e as rotas públicas de /f/{slug}
    attendance.py         funil, tempo de resposta, análise com IA (uma, em lote, visão geral)
    journeys.py           funil, lista, detalhe, jornada do contato, ligar à mão e simulador
    evolution.py          instâncias: cadastro, QR, webhook, Pixel/token, simulação
    rules.py              regras de palavra-chave + /simulate
    broadcasts.py         campanhas: audiência, teste, criar/iniciar/pausar/cancelar, detalhe
    crm.py                conversas da linha: etapa, nota, sync, resposta, disparo e o
                          payload cru de uma mensagem (/messages/{id}/payload)
    auth.py               login, refresh, troca de senha e cadastro de usuários
    webhook.py            /webhook/evolution (token por linha) e /webhook/whatsapp
    contacts.py           leads e o log cru dos webhooks
    conversions.py        disparo manual, histórico e retry
    config.py             config global (admin)
    numbers.py            linhas da Cloud API (admin)
    prospecting.py        varredura, CRM e fila de abordagem (admin)
  services/
    evolution.py          cliente da Evolution API, com fallback de formato v2 -> v1
    rules.py              motor das palavras-chave: normalização, match e valor
    meta_capi.py          montagem e envio do evento CAPI
    meta_ads.py           Marketing API: campanha/objetivo do anúncio e o mapa objetivo -> evento
    whatsapp_cloud.py     Graph API: status, subscribe, texto e template
    apify.py              dispara o actor, acompanha o run, normaliza o lugar
    geo.py                geocode (Nominatim), haversine, área circular
    google_ads.py         OAuth + uploadClickConversions
    generic_webhook.py    POST assinado
    dispatch.py           orquestra os destinos e registra cada tentativa

backend/tests/
  test_auth.py            fumaça do login: 401 sem token, papéis, refresh, troca de senha
  test_payload.py         webhook -> mensagem -> payload cru servido sob demanda
  test_campaigns.py       etiqueta de origem, cache de campanha e evento pelo objetivo
  test_access.py          admin vê tudo, operação só as linhas dela (login de verdade)
  test_forms.py           painel, página pública, resposta -> lead com jornada
  test_attendance.py      funil, tempo de resposta, regra que move etapa e a IA (com dublê)
  test_journey.py         coletor, regra de atribuição e os três métodos de match
  test_broadcasts.py      texto, audiência, teste, fila, descadastro, respostas e pausa por falha
```

## Notas

- O `externalAdReply` pode vir em profundidades diferentes conforme o tipo de mensagem
  (texto, imagem com legenda, botão). A busca do `ctwaClid` é recursiva, em vez de fixar
  um caminho que muda a cada tipo.
- A atribuição **nunca é sobrescrita**. O bloco do anúncio só vem na primeira mensagem
  depois do clique; nas seguintes o lead já carrega o `ctwa_clid`, e o ingest só preenche
  campo que ainda estava vazio.
- Mensagem repetida não vira lead nem evento duplicado: o `key.id` da Evolution é a
  chave de dedupe, e a reentrega do mesmo evento é ignorada.
- Grupo, status e newsletter são descartados na entrada — não são conversa de pessoa.
- O resumo da última mensagem e o não-lido ficam desnormalizados em `contacts`: a lista do
  CRM precisa deles em uma consulta só, e juntar `messages` por linha da tela não escala.
  O sync nunca rebaixa esse resumo — o que o webhook gravou em tempo real é mais fresco.
- O payload de request é gravado **antes** do envio, então um destino que recusa ainda
  deixa visível o JSON exato que foi montado.
- `event_id` é único por conversão; o Meta deduplica por ele, então o retry é seguro.
- O webhook responde 200 mesmo em erro de processamento — reentregar em loop um payload
  quebrado não resolve nada, e o motivo fica no log.
- O token da URL do webhook autentica **por linha**: um POST com o token de um cliente
  não escreve na base de outro.
- O cap diário e o intervalo da abordagem contam **por linha** — cada número tem a sua
  reputação, então somar o volume de todos penalizaria quem não disparou.
- O dedupe do import de prospects também é por linha: a mesma empresa pode ser lead de
  dois clientes diferentes sem uma varredura anular a outra.
- Apagar uma varredura **não** apaga os prospects dela. A varredura é só a procedência.
- A Evolution API não é um produto oficial da Meta. Ela conecta como dispositivo pareado,
  o que significa risco de bloqueio do número se o volume e o conteúdo parecerem spam.
  Número em ficha do Google Maps é dado de contato comercial público, mas abordagem em
  massa tem consequência prática — o intervalo entre envios, o limite diário e o filtro
  de "só celular" existem para isso.
