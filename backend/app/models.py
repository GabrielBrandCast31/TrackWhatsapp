"""Tabelas da plataforma de trackeamento."""

from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Setting(Base):
    """Config editavel pela UI (token, pixel id, credenciais Google...).

    Guardada em key/value para nao precisar de migration a cada campo novo.
    """

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WaNumber(Base):
    """Um numero de WhatsApp gerido pela plataforma.

    Cada numero e uma linha independente: credenciais proprias da Cloud API e,
    opcionalmente, destinos de conversao proprios (`overrides`). O que nao for
    sobrescrito aqui cai na configuracao global de `settings`.

    Todo lead, prospect e abordagem carrega o numero de onde veio — e assim que
    a plataforma atende varios clientes sem misturar base.
    """

    __tablename__ = "wa_numbers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(120))                      # "Clinica X", "Loja Centro"
    phone_number_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    business_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    app_secret: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verify_token: Mapped[str | None] = mapped_column(String(255), nullable=True)
    graph_version: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # --- canal ---
    # "evolution" (padrao, Evolution API) ou "cloud" (Cloud API oficial da Meta,
    # que agora vive escondida na area de admin). O canal decide por onde a linha
    # recebe mensagem e por onde ela envia.
    channel: Mapped[str] = mapped_column(String(16), default="evolution")

    # --- Evolution API ---
    # `phone_number_id` da linha Evolution guarda a chave sintetica "evo:<instance>"
    # (veja numbers.evo_routing_key): a coluna e NOT NULL e unica desde a versao
    # Cloud-only, e reaproveita-la mantem roteamento e unicidade sem recriar tabela.
    evo_base_url: Mapped[str | None] = mapped_column(Text, nullable=True)      # https://evo.seudominio.com
    evo_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)       # header apikey
    evo_instance: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    evo_state: Mapped[str | None] = mapped_column(String(32), nullable=True)   # open | connecting | close
    evo_owner_jid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # segredo na URL do webhook: e o que prova que o POST veio da SUA Evolution.
    webhook_token: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    # chave PUBLICA da tag do site (`/t/tl.js?k=`). Nao e segredo — vai no HTML de
    # qualquer visitante —, so diz de qual linha e a jornada que chega no coletor.
    site_key: Mapped[str | None] = mapped_column(String(32), unique=True, index=True, nullable=True)

    # cache do ultimo /status — evita bater na Graph API so pra desenhar a lista
    display_phone_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verified_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    quality_rating: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # --- vinculo com a Cloud API oficial (linha Evolution) ---
    # O mesmo numero pode estar na Evolution (WhatsApp Web) e registrado no WABA da
    # Meta (coexistencia). Qualidade e limite de envio so existem do lado da Meta,
    # e template aprovado so sai por la — por isso a linha Evolution pode guardar
    # o Phone Number ID real da Meta. O token mora em `access_token` e o WABA em
    # `business_account_id`, as mesmas colunas da linha Cloud.
    meta_phone_number_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    messaging_limit_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)  # TIER_1K...
    meta_status: Mapped[str | None] = mapped_column(String(32), nullable=True)  # CONNECTED | FLAGGED...
    quality_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quality_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)

    # subconjunto das chaves de settings_store.DEFAULTS. Chave ausente = herda o global.
    overrides: Mapped[dict] = mapped_column(JSON, default=dict)

    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Contact(Base):
    """Uma pessoa que iniciou conversa no WhatsApp, com o rastreio de origem."""

    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wa_id: Mapped[str] = mapped_column(String(32), index=True)
    # Identificador LID (`<id>@lid`). Desde a migracao de enderecamento do WhatsApp,
    # a conversa individual pode chegar identificada por ele em vez do telefone.
    # Guardado por dois motivos: e por ele que a Evolution indexa a conversa (buscar
    # o historico por `<telefone>@s.whatsapp.net` volta vazio), e e o que permite
    # reconhecer a mesma pessoa quando o telefone finalmente aparece.
    wa_lid: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str | None] = mapped_column(String(160), nullable=True)

    # --- atribuicao Meta (Click to WhatsApp) ---
    ctwa_clid: Mapped[str | None] = mapped_column(String(512), index=True, nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)      # ad id
    source_type: Mapped[str | None] = mapped_column(String(32), nullable=True)    # "ad" | "post"
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    ad_headline: Mapped[str | None] = mapped_column(Text, nullable=True)
    ad_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # onde o anuncio rodou: "instagram" | "facebook" | ... (`externalAdReply.sourceApp`
    # ou `entryPointConversionApp`). O `ad_id` sozinho nao diz em qual app a pessoa clicou.
    ad_source_app: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # --- atribuicao Google ---
    gclid: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    wbraid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gbraid: Mapped[str | None] = mapped_column(String(255), nullable=True)

    utm: Mapped[dict] = mapped_column(JSON, default=dict)

    # --- jornada no site (framework Web -> WhatsApp) ---
    # O lead guarda so a REFERENCIA da jornada; a jornada inteira mora em
    # `tracking_events` e e consultada pelo `transaction_id` (= TL_ID).
    transaction_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    visitor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_utm: Mapped[dict] = mapped_column(JSON, default=dict)   # aquisicao
    last_utm: Mapped[dict] = mapped_column(JSON, default=dict)    # conversao
    fbp: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fbc: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ttclid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    landing_page: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # como a conversa foi ligada a jornada: transaction_id | protocol | temporal |
    # probabilistic | manual. Todo match registra metodo e score.
    match_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    whatsapp_arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    first_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone_number_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # --- CRM da linha ---
    # A conversa e o registro do CRM: nao ha uma segunda tabela de "card". Etapa,
    # nota e o resumo da ultima mensagem moram aqui porque a lista do CRM precisa
    # deles em uma consulta so — juntar `messages` a cada linha da tela nao escala.
    stage: Mapped[str] = mapped_column(String(16), default="novo", index=True)
    stage_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # --- funil de atendimento (app.funnel) ---
    # Quando o lead ALCANCOU cada etapa. O funil conta por aqui, nao pela etapa
    # atual: quem ja fechou tambem passou por MQL, conversa, agendamento e
    # comparecimento — e quem foi perdido continua contando ate onde chegou.
    mql_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    conversation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lost_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deal_value: Mapped[float | None] = mapped_column(Float, nullable=True)   # valor do fechamento
    # valor do orcamento/proposta enviado (etapa "agendado" quando o funil a chama
    # de "Orcamento enviado" / "Proposta enviada")
    quote_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    # quem mexeu por ultimo na etapa: manual | auto | rule | ai
    stage_source: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # sinais crus do atendimento: primeira resposta do atendente e o cliente
    # voltando a falar depois dela ("continuou a conversa")
    first_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    customer_replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # pediu pra nao receber campanha ("SAIR"). Campanha nenhuma inclui quem tem isso.
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # webhook = falou com a gente depois de conectar; sync = veio do historico da
    # instancia; simulado = criado pelo simulador da tela.
    origin: Mapped[str] = mapped_column(String(16), default="webhook")
    profile_pic_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    last_message_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_message_from_me: Mapped[bool] = mapped_column(Boolean, default=False)
    unread_count: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # por qual linha esse lead entrou. O mesmo wa_id falando com dois numeros
    # gera dois contatos — cada um com a atribuicao da sua campanha.
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    messages: Mapped[list["Message"]] = relationship(back_populates="contact", cascade="all, delete-orphan")
    conversions: Mapped[list["Conversion"]] = relationship(back_populates="contact", cascade="all, delete-orphan")

    @property
    def has_attribution(self) -> bool:
        return bool(self.ctwa_clid or self.gclid or self.wbraid or self.gbraid)


class FollowupTask(Base):
    """Uma mensagem de follow-up programada para um lead (app.followup).

    Dois tipos: o retorno combinado (o cliente pede pra chamar depois, ou o
    atendente agenda) e o follow-up de quem parou de responder. Para sozinha se o
    cliente responder ou o lead mudar de etapa.
    Nao dispara evento de conversao — so mensagem e etapa do funil.
    """

    __tablename__ = "followup_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    wa_number_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    step: Mapped[int] = mapped_column(Integer, default=1)
    text: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending|sent|canceled|error
    source: Mapped[str] = mapped_column(String(16), default="keyword")              # keyword | manual | silence
    # retorno = o cliente pediu pra chamar depois; sem_resposta = parou de responder.
    # Nulo nas linhas antigas: conta como retorno.
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # etapa em que o lead ficou ao programar; se mudar, a sequencia para
    expect_stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    wamid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContactTouch(Base):
    """Um ponto de contato do lead com uma midia, com data: visita ao site ou anuncio.

    E so registro para a linha do tempo do lead e o relatorio "site + anuncio".
    Nada de conversao le daqui: a atribuicao que vai pro Meta/Google continua
    sendo a do proprio `Contact` (ctwa_clid, gclid, utm), que esta tabela nao altera.
    """

    __tablename__ = "contact_touches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    wa_number_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    kind: Mapped[str] = mapped_column(String(16))           # site | ad
    # identifica o toque pra nao gravar o mesmo duas vezes: site:<TL_ID> | ad:<ctwa_clid>
    key: Mapped[str] = mapped_column(String(600), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    channel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TrackingEvent(Base):
    """Um evento da jornada do visitante no site — 1 linha por evento.

    O campo de ligacao e `transaction_id` = TL_ID: tudo que acontece da primeira
    visita ao clique no WhatsApp fica amarrado a ele, e e por ele que a conversa
    que chega depois recupera de qual anuncio a pessoa veio.

    Cada evento carrega a foto da atribuicao naquele momento (UTMs da URL, first
    touch, last touch e os click ids). A regra "visita direta nao apaga origem
    valida" e aplicada de novo no servidor ao montar a jornada (app.journey).
    """

    __tablename__ = "tracking_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # client_id do framework = a linha (cliente) dona do site
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="CASCADE"), index=True, nullable=True
    )

    # --- jornada ---
    transaction_id: Mapped[str] = mapped_column(String(64), index=True)
    visitor_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    # protocolo curto anexado ao clique (ex.: TL-8F3K2Q), quando o site prefere
    # isso ao TL_ID inteiro na mensagem
    protocol: Mapped[str | None] = mapped_column(String(24), index=True, nullable=True)

    # --- evento ---
    event_name: Mapped[str] = mapped_column(String(48), index=True)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    props: Mapped[dict] = mapped_column(JSON, default=dict)

    # --- pagina ---
    page_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_referrer: Mapped[str | None] = mapped_column(Text, nullable=True)
    landing_page: Mapped[str | None] = mapped_column(Text, nullable=True)
    hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # --- UTMs: as da URL atual, o first touch e o last touch ---
    utm_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    utm_medium: Mapped[str | None] = mapped_column(String(255), nullable=True)
    utm_campaign: Mapped[str | None] = mapped_column(String(255), nullable=True)
    utm_content: Mapped[str | None] = mapped_column(String(255), nullable=True)
    utm_term: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_utm_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_utm_medium: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_utm_campaign: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_utm_content: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_utm_term: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_utm_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_utm_medium: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_utm_campaign: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_utm_content: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_utm_term: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # --- Meta / Google / TikTok ---
    fbclid: Mapped[str | None] = mapped_column(String(512), nullable=True)
    fbp: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fbc: Mapped[str | None] = mapped_column(String(512), nullable=True)
    gclid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gbraid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    wbraid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gad_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ttclid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ttp: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # --- GA4 ---
    ga_client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ga_session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ga_session_number: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # --- tecnico ---
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# Etapas do CRM de conversa = o funil de atendimento. A ordem aqui e a ordem das
# colunas do kanban e das etapas do funil (veja app.funnel).
CONTACT_STAGES = ("novo", "mql", "conversando", "agendado", "compareceu", "followup", "fechado", "perdido")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    wamid: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    direction: Mapped[str] = mapped_column(String(8), default="in")  # in | out
    msg_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # O objeto da mensagem exatamente como chegou (`data` do webhook, ou a linha
    # devolvida pela Evolution no "puxar historico"). E daqui que a tela mostra o
    # payload cru de uma mensagem especifica.
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    # Qual POST do webhook trouxe esta mensagem. Guardado porque `raw` e so a
    # mensagem: o envelope (event, instance, date_time) e o resto do lote ficam
    # no WebhookLog, e sem esse ponteiro nao havia como achar QUAL log era o
    # desta mensagem — so dava pra chutar pelo horario. Nulo em mensagem que veio
    # do historico da instancia, que nao passa por webhook nenhum.
    webhook_log_id: Mapped[int | None] = mapped_column(
        ForeignKey("webhook_logs.id", ondelete="SET NULL"), index=True, nullable=True
    )
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    contact: Mapped["Contact"] = relationship(back_populates="messages")


class Conversion(Base):
    """Um evento de conversao registrado para um contato."""

    __tablename__ = "conversions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    event_name: Mapped[str] = mapped_column(String(64), default="Lead")
    event_id: Mapped[str] = mapped_column(String(80), unique=True)  # dedup entre CAPI e Pixel
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="BRL")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    # manual = botao na tela de Leads; rule = palavra-chave do atendente;
    # auto = primeiro contato com atribuicao.
    source: Mapped[str] = mapped_column(String(16), default="manual")
    rule_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    contact: Mapped["Contact"] = relationship(back_populates="conversions")
    dispatches: Mapped[list["Dispatch"]] = relationship(
        back_populates="conversion", cascade="all, delete-orphan", order_by="Dispatch.id"
    )


class Dispatch(Base):
    """Tentativa de envio de uma conversao para um destino especifico."""

    __tablename__ = "dispatches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversion_id: Mapped[int] = mapped_column(ForeignKey("conversions.id", ondelete="CASCADE"), index=True)
    destination: Mapped[str] = mapped_column(String(32))  # meta_capi | meta_capi_page | google_ads | webhook
    status: Mapped[str] = mapped_column(String(16), default="pending")  # ok | error | skipped
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    response_body: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversion: Mapped["Conversion"] = relationship(back_populates="dispatches")


class WebhookLog(Base):
    """Payload cru de tudo que a Meta manda — indispensavel pra depurar tracking."""

    __tablename__ = "webhook_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone_number_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdCampaign(Base):
    """Cache de "de qual campanha e esse anuncio", por `ad_id`.

    O WhatsApp so entrega o id do anuncio (`externalAdReply.sourceId`). Nome da
    campanha, conjunto e objetivo vem da Marketing API do Meta
    (`GET /{ad_id}?fields=campaign{objective}...`) — consulta que precisa de token
    com `ads_read` e que nao pode rodar a cada tela aberta. Por isso fica aqui.

    `ad_id` e global no Meta, entao a chave nao carrega linha: dois clientes nunca
    dividem o mesmo anuncio. `manual` marca o que alguem preencheu na mao (sem
    token de anuncios) — esse registro nunca e sobrescrito pela consulta.
    """

    __tablename__ = "ad_campaigns"

    ad_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ad_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    adset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    adset_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    campaign_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    campaign_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    objective: Mapped[str | None] = mapped_column(String(64), nullable=True)            # OUTCOME_LEADS...
    optimization_goal: Mapped[str | None] = mapped_column(String(64), nullable=True)    # CONVERSATIONS...

    # resolved | error | manual
    status: Mapped[str] = mapped_column(String(16), default="resolved")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    manual: Mapped[bool] = mapped_column(Boolean, default=False)
    # linha cujo token resolveu o anuncio a partir da URL de um formulario: so as
    # respostas dessa linha mostram o nome (id na URL e publico, o nome nao)
    resolved_number_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class KeywordRule(Base):
    """Regra que dispara um evento de conversao quando uma palavra-chave aparece.

    O caso principal e o do atendente: quando ELE responde no chat com o termo
    combinado ("Agradecemos a confianca", "Seu horario esta confirmado"), a
    conversa virou lead/venda de verdade — e e esse o momento de mandar o evento
    pro Meta, nao a hora em que a pessoa so disse "oi".

    `direction` escolhe quem precisa ter mandado a mensagem:
      attendant -> mensagem que SAIU do numero (fromMe=true na Evolution)
      customer  -> mensagem que o cliente mandou
      any       -> qualquer uma das duas

    `wa_number_id` nulo faz a regra valer para todas as linhas.
    """

    __tablename__ = "keyword_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="CASCADE"), index=True, nullable=True
    )

    event_name: Mapped[str] = mapped_column(String(64), default="Lead")
    keyword: Mapped[str] = mapped_column(String(240))
    match_mode: Mapped[str] = mapped_column(String(8), default="broad")     # broad | exact
    direction: Mapped[str] = mapped_column(String(16), default="attendant")  # attendant | customer | any

    value_mode: Mapped[str] = mapped_column(String(8), default="none")      # none | fixed | extract
    value_fixed: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="BRL")

    # Sem ctwa_clid o Meta nao liga o evento a nenhuma campanha. Ligado por padrao
    # pra nao encher o Events Manager de evento que nao atribui nada.
    require_attribution: Mapped[bool] = mapped_column(Boolean, default=True)
    once_per_contact: Mapped[bool] = mapped_column(Boolean, default=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # etapa do funil para onde o lead avanca quando a regra casa ("Seu horario
    # esta confirmado" -> agendado). Nunca rebaixa. Nulo = nao mexe na etapa.
    set_stage: Mapped[str | None] = mapped_column(String(16), nullable=True)

    hits: Mapped[int] = mapped_column(Integer, default=0)
    last_fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------------------
# CRM de prospeccao ativa: varredura no mapa (Apify) -> prospect -> abordagem
# no WhatsApp -> quando responde, vira Contact e entra no fluxo de conversao.
# ---------------------------------------------------------------------------

# Etapas do funil. A ordem aqui e a ordem que a UI mostra.
STAGES = ("novo", "contatado", "respondeu", "qualificado", "ganho", "perdido")


class ProspectSearch(Base):
    """Uma varredura por raio: o que rodou no Apify e o que voltou dela."""

    __tablename__ = "prospect_searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(240))
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )
    terms: Mapped[list] = mapped_column(JSON, default=list)          # ["clinica odontologica"]
    center_lat: Mapped[float] = mapped_column(Float)
    center_lng: Mapped[float] = mapped_column(Float)
    radius_km: Mapped[float] = mapped_column(Float)
    location_label: Mapped[str | None] = mapped_column(Text, nullable=True)  # endereco digitado
    max_per_term: Mapped[int] = mapped_column(Integer, default=50)

    actor: Mapped[str] = mapped_column(String(120), default="compass/crawler-google-places")
    apify_run_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    dataset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    apify_input: Mapped[dict] = mapped_column(JSON, default=dict)

    # queued -> running -> succeeded | failed. `imported` = resultado ja virou prospect.
    status: Mapped[str] = mapped_column(String(16), default="queued")
    imported: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    items_found: Mapped[int] = mapped_column(Integer, default=0)
    prospects_new: Mapped[int] = mapped_column(Integer, default=0)
    prospects_dupe: Mapped[int] = mapped_column(Integer, default=0)
    prospects_skipped: Mapped[int] = mapped_column(Integer, default=0)  # fora do raio / sem telefone
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    prospects: Mapped[list["Prospect"]] = relationship(back_populates="search")


class Prospect(Base):
    """Um potencial cliente achado no mapa. E o registro do CRM."""

    __tablename__ = "prospects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # a varredura e so a procedencia: apagar a busca nao apaga o lead do CRM.
    search_id: Mapped[int | None] = mapped_column(
        ForeignKey("prospect_searches.id", ondelete="SET NULL"), index=True, nullable=True
    )
    place_id: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    # de quem e esse lead. O dedupe por place_id/telefone acontece DENTRO do numero:
    # dois clientes podem prospectar a mesma empresa sem se atrapalhar.
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )

    name: Mapped[str] = mapped_column(String(240))
    category: Mapped[str | None] = mapped_column(String(160), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    state: Mapped[str | None] = mapped_column(String(120), nullable=True)

    phone_e164: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    phone_raw: Mapped[str | None] = mapped_column(String(48), nullable=True)
    phone_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)  # mobile | landline | unknown
    website: Mapped[str | None] = mapped_column(Text, nullable=True)
    email: Mapped[str | None] = mapped_column(String(240), nullable=True)

    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    reviews_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    maps_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    stage: Mapped[str] = mapped_column(String(16), default="novo", index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # preenchido quando o prospect responde no WhatsApp — amarra o CRM ao tracking.
    contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    last_outreach_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    search: Mapped["ProspectSearch | None"] = relationship(back_populates="prospects")
    outreaches: Mapped[list["Outreach"]] = relationship(
        back_populates="prospect", cascade="all, delete-orphan", order_by="Outreach.id"
    )


class Outreach(Base):
    """Uma tentativa de abordagem ativa no WhatsApp, com request e response crus."""

    __tablename__ = "outreaches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prospect_id: Mapped[int] = mapped_column(ForeignKey("prospects.id", ondelete="CASCADE"), index=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )

    kind: Mapped[str] = mapped_column(String(16), default="template")  # template | text
    template_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    template_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    body_preview: Mapped[str | None] = mapped_column(Text, nullable=True)

    to_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wamid: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # queued -> sent | failed. `skipped` = barrado pelo cap diario ou sem telefone.
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    response_body: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    prospect: Mapped["Prospect"] = relationship(back_populates="outreaches")


BROADCAST_STATUSES = ("draft", "running", "paused", "done", "canceled")


class Broadcast(Base):
    """Campanha de disparo para os contatos do CRM de uma linha.

    A audiencia e congelada na criacao (`BroadcastRecipient`): mexer no CRM depois
    nao muda quem recebe, e o progresso tem um denominador fixo.
    """

    __tablename__ = "broadcasts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="CASCADE"), index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(16), default="text")  # text | template
    # por onde a campanha sai: "evolution" | "cloud". Vazio = canal da linha. Linha
    # Evolution com vinculo Meta pode disparar template pela API oficial.
    via: Mapped[str | None] = mapped_column(String(16), nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    template_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    template_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    template_params: Mapped[list] = mapped_column(JSON, default=list)
    # o filtro que gerou a audiencia, so pra mostrar depois de onde ela saiu
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    # intervalo entre envios: minimo + sorteio de ate `jitter` segundos a mais.
    # Ritmo fixo de robo e o que mais chama atencao do WhatsApp.
    throttle_seconds: Mapped[int] = mapped_column(Integer, default=20)
    jitter_seconds: Mapped[int] = mapped_column(Integer, default=15)
    daily_cap: Mapped[int] = mapped_column(Integer, default=200)
    # janela de envio no fuso local (BROADCAST_TZ): fora dela a fila espera.
    window_start_hour: Mapped[int] = mapped_column(Integer, default=8)
    window_end_hour: Mapped[int] = mapped_column(Integer, default=20)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    # por que parou sozinha (ex.: falhas seguidas = linha desconectada)
    pause_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    recipients: Mapped[list["BroadcastRecipient"]] = relationship(
        back_populates="broadcast", cascade="all, delete-orphan"
    )


class BroadcastRecipient(Base):
    """Um destinatario da campanha, com o texto final e o request/response crus."""

    __tablename__ = "broadcast_recipients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    broadcast_id: Mapped[int] = mapped_column(ForeignKey("broadcasts.id", ondelete="CASCADE"), index=True)
    contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    wa_number_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    to: Mapped[str] = mapped_column(String(64))
    # queued -> sent | failed | skipped (descadastrou, cap do dia, campanha cancelada)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    wamid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    response_body: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    broadcast: Mapped["Broadcast"] = relationship(back_populates="recipients")


class LeadForm(Base):
    """Formulario de captacao (estilo Typeform), publicado em /f/{slug}.

    Pertence a uma linha (o "cliente"): cada resposta vira conversa no CRM dessa
    linha, com a jornada do site ligada pelo TL_ID quando a tag esta na pagina.
    """

    __tablename__ = "lead_forms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="CASCADE"), index=True, nullable=True
    )
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))                    # nome interno
    headline: Mapped[str] = mapped_column(Text, default="")            # o que o lead ve
    description: Mapped[str] = mapped_column(Text, default="")
    fields: Mapped[list] = mapped_column(JSON, default=list)
    theme: Mapped[dict] = mapped_column(JSON, default=dict)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    thank_you: Mapped[str] = mapped_column(Text, default="")
    whatsapp_notify: Mapped[str] = mapped_column(String(40), default="")   # avisa a equipe
    create_lead: Mapped[bool] = mapped_column(Boolean, default=True)       # vira conversa no CRM
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    pixel_id: Mapped[str] = mapped_column(String(32), default="")
    capi_token: Mapped[str] = mapped_column(Text, default="")              # segredo: nunca sai no publico
    logo_url: Mapped[str] = mapped_column(Text, default="")
    # criterios de qualificacao e o evento QualifiedLead (ver app/qualification.py)
    qualification: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class FormResponse(Base):
    __tablename__ = "form_responses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    form_id: Mapped[int] = mapped_column(ForeignKey("lead_forms.id", ondelete="CASCADE"), index=True)
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    transaction_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    # qualificacao: True/False; None = formulario sem criterio na hora do envio
    qualified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    qualified_source: Mapped[str | None] = mapped_column(String(8), nullable=True)  # auto | manual
    qualification: Mapped[dict] = mapped_column(JSON, default=dict)                 # score, regras que bateram
    qualified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # evento QualifiedLead no Meta: sent | failed | skipped (sem Pixel/token)
    ql_event_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ql_event_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    ql_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # fbp/fbc/url da visita: o evento pode sair depois (classificacao manual)
    capi_ctx: Mapped[dict] = mapped_column(JSON, default=dict)
    # linha na planilha do Google Sheets: sent | failed (None = formulario sem planilha)
    sheets_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sheets_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # quiz: pontos somados e o titulo do resultado na hora do envio
    quiz_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    quiz_result: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class FormPartial(Base):
    """Preenchimento em andamento: a pagina publica grava a cada pergunta.

    Uma linha por visita (`session_key` vem do navegador). Quando o envio fecha,
    `response_id` aponta pra resposta; sem ele, a pessoa abandonou no meio.
    """

    __tablename__ = "form_partials"
    __table_args__ = (UniqueConstraint("form_id", "session_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    form_id: Mapped[int] = mapped_column(ForeignKey("lead_forms.id", ondelete="CASCADE"), index=True)
    session_key: Mapped[str] = mapped_column(String(64))
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    step: Mapped[int] = mapped_column(Integer, default=0)          # ultima pergunta alcancada (0 = primeira)
    response_id: Mapped[int | None] = mapped_column(
        ForeignKey("form_responses.id", ondelete="SET NULL"), index=True, nullable=True
    )
    transaction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, index=True)


class UserNumber(Base):
    """Quais linhas (clientes) um usuario de operacao enxerga. Admin ve todas."""

    __tablename__ = "user_numbers"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    wa_number_id: Mapped[int] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ConversationAnalysis(Base):
    """Avaliacao de uma conversa feita pela IA (Gemini).

    Uma linha por analise: guarda a foto da conversa naquele momento
    (`last_message_id`), entao da pra saber se ela ja esta velha — chegou
    mensagem depois — sem reanalisar tudo a cada tela aberta.
    """

    __tablename__ = "conversation_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="ok")   # ok | error
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(16), nullable=True)      # positivo | neutro | negativo
    temperature: Mapped[str | None] = mapped_column(String(16), nullable=True)    # quente | morno | frio
    is_mql: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    mql_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggested_stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    stage_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)            # 0-10, nota do atendimento
    criteria: Mapped[dict] = mapped_column(JSON, default=dict)                   # nota por criterio
    strengths: Mapped[list] = mapped_column(JSON, default=list)
    improvements: Mapped[list] = mapped_column(JSON, default=list)
    objections: Mapped[list] = mapped_column(JSON, default=list)                 # categorias
    objection_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    applied_stage: Mapped[str | None] = mapped_column(String(16), nullable=True)  # etapa que a IA moveu

    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class User(Base):
    """Quem pode entrar no painel.

    `role` separa dois niveis: `admin` ve tudo (inclusive a area de prospeccao,
    Cloud API, destinos e o cadastro de usuarios) e `user` fica so na operacao do
    dia a dia — conexao, rastreamento, CRM da linha, leads e conversoes.

    A senha vive aqui como hash PBKDF2 com salt (veja app.auth); o texto puro
    nunca e gravado nem logado.
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="user")  # admin | user
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Dono da plataforma: um admin que alem de tudo enxerga a tela de super admin
    # (visao de todos os clientes + relatorio no WhatsApp). So outro super mexe nele.
    is_super: Mapped[bool] = mapped_column(Boolean, default=False)
    # id do Facebook (escopado pelo app) vinculado pelo proprio usuario logado.
    # So quem vinculou entra com "Entrar com Facebook" — o login nunca cria conta.
    facebook_id: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MetaConnection(Base):
    """Conta do Facebook conectada a uma linha por OAuth (app.routers.meta).

    O token aqui e o de usuario de longa duracao (~60 dias). Pixel e conta de
    anuncios escolhidos depois do login viram `overrides` da linha, como se
    tivessem sido colados a mao; a Pagina escolhida recebe a inscricao do app no
    webhook `leadgen`, e o token da Pagina (que nao expira) busca cada lead.
    """

    __tablename__ = "meta_connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wa_number_id: Mapped[int] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="CASCADE"), unique=True, index=True
    )
    fb_user_id: Mapped[str] = mapped_column(String(64))
    fb_user_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    access_token: Mapped[str] = mapped_column(Text)                     # segredo
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scopes: Mapped[list] = mapped_column(JSON, default=list)

    ad_account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)   # act_123
    ad_account_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    pixel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pixel_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    page_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    page_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    page_token: Mapped[str | None] = mapped_column(Text, nullable=True)            # segredo
    leads_subscribed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    connected_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MetaLead(Base):
    """Lead de formulario nativo (Lead Ads) recebido de uma Pagina conectada."""

    __tablename__ = "meta_leads"
    __table_args__ = (UniqueConstraint("leadgen_id", "wa_number_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    leadgen_id: Mapped[str] = mapped_column(String(64), index=True)
    wa_number_id: Mapped[int] = mapped_column(ForeignKey("wa_numbers.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    form_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    form_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ad_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ad_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    campaign_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    campaign_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    field_data: Mapped[dict] = mapped_column(JSON, default=dict)
    contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    lead_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Demand(Base):
    """Demanda do painel do gestor: uma tarefa com cliente, responsavel e prazo.

    `wa_number_id` e o cliente (linha) a que ela se refere — opcional, porque
    existe demanda interna. O admin ve todas; o usuario de operacao so as que
    criou ou que foram atribuidas a ele (veja app.routers.demands).
    """

    __tablename__ = "demands"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    wa_number_id: Mapped[int | None] = mapped_column(
        ForeignKey("wa_numbers.id", ondelete="SET NULL"), index=True, nullable=True
    )
    assignee_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    priority: Mapped[str] = mapped_column(String(16), default="media")   # baixa | media | alta | urgente
    status: Mapped[str] = mapped_column(String(16), default="aberta", index=True)  # aberta | andamento | concluida
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
