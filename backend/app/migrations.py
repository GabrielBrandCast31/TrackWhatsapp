"""Migracoes leves de schema, rodadas no startup.

`create_all` cria tabela nova mas nao mexe em tabela que ja existe. Como o banco
de producao aqui e um SQLite/Postgres pequeno e o unico tipo de mudanca ate agora
e "coluna nova opcional", um ALTER TABLE idempotente resolve sem trazer Alembic.
"""

import logging

from sqlalchemy import inspect, text

log = logging.getLogger(__name__)

# tabela -> coluna -> tipo SQL (compativel com SQLite e Postgres)
_COLUMNS: dict[str, dict[str, str]] = {
    "contacts": {
        "wa_number_id": "INTEGER",
        # enderecamento por LID do WhatsApp
        "wa_lid": "VARCHAR(32)",
        # CRM por linha
        "stage": "VARCHAR(16)",
        "stage_changed_at": "TIMESTAMP",
        "note": "TEXT",
        "origin": "VARCHAR(16)",
        "profile_pic_url": "TEXT",
        "last_message_at": "TIMESTAMP",
        "last_message_body": "TEXT",
        "last_message_from_me": "BOOLEAN",
        "unread_count": "INTEGER",
        "synced_at": "TIMESTAMP",
        # app onde o anuncio rodou (instagram / facebook)
        "ad_source_app": "VARCHAR(32)",
        # jornada no site: referencia ao TL_ID e a atribuicao recuperada dele
        "transaction_id": "VARCHAR(64)",
        "visitor_id": "VARCHAR(64)",
        "session_id": "VARCHAR(64)",
        "first_utm": "JSON",
        "last_utm": "JSON",
        "fbp": "VARCHAR(255)",
        "fbc": "VARCHAR(512)",
        "ttclid": "VARCHAR(255)",
        "landing_page": "TEXT",
        "page_url": "TEXT",
        "match_method": "VARCHAR(16)",
        "match_score": "FLOAT",
        "whatsapp_arrived_at": "TIMESTAMP",
        # funil de atendimento: quando o lead alcancou cada etapa
        "mql_at": "TIMESTAMP",
        "conversation_at": "TIMESTAMP",
        "scheduled_at": "TIMESTAMP",
        "attended_at": "TIMESTAMP",
        "closed_at": "TIMESTAMP",
        "lost_at": "TIMESTAMP",
        "deal_value": "FLOAT",
        "quote_value": "FLOAT",
        "stage_source": "VARCHAR(8)",
        "first_response_at": "TIMESTAMP",
        "customer_replied_at": "TIMESTAMP",
        # descadastro das campanhas de disparo
        "opted_out_at": "TIMESTAMP",
    },
    "keyword_rules": {"set_stage": "VARCHAR(16)"},
    # ponteiro da mensagem pro POST de webhook que a trouxe (ver o payload cru)
    "messages": {"webhook_log_id": "INTEGER"},
    # follow-up: retorno combinado x follow-up de quem parou de responder
    "ad_campaigns": {"resolved_number_id": "INTEGER"},
    "followup_tasks": {"kind": "VARCHAR(16)", "expect_stage": "VARCHAR(16)"},
    "prospects": {"wa_number_id": "INTEGER"},
    "prospect_searches": {"wa_number_id": "INTEGER"},
    "outreaches": {"wa_number_id": "INTEGER"},
    "webhook_logs": {"wa_number_id": "INTEGER", "phone_number_id": "VARCHAR(64)"},
    # linha passou a ter canal: Evolution API (padrao) ou Cloud API (admin)
    "wa_numbers": {
        "channel": "VARCHAR(16)",
        "evo_base_url": "TEXT",
        "evo_api_key": "TEXT",
        "evo_instance": "VARCHAR(120)",
        "evo_state": "VARCHAR(32)",
        "evo_owner_jid": "VARCHAR(64)",
        "webhook_token": "VARCHAR(64)",
        # chave publica da tag do site
        "site_key": "VARCHAR(32)",
        # vinculo com a Cloud API: qualidade do numero e disparo por template
        "meta_phone_number_id": "VARCHAR(64)",
        "messaging_limit_tier": "VARCHAR(32)",
        "meta_status": "VARCHAR(32)",
        "quality_checked_at": "TIMESTAMP",
        "quality_error": "TEXT",
    },
    # campanha pode sair pela API oficial mesmo numa linha Evolution
    "broadcasts": {"via": "VARCHAR(16)"},
    # qualificacao do formulario e o evento QualifiedLead
    "lead_forms": {"qualification": "JSON"},
    "form_responses": {
        "quiz_score": "FLOAT",
        "quiz_result": "VARCHAR(120)",
        "qualified": "BOOLEAN",
        "qualified_source": "VARCHAR(8)",
        "qualification": "JSON",
        "qualified_at": "TIMESTAMP",
        "ql_event_status": "VARCHAR(16)",
        "ql_event_error": "TEXT",
        "ql_event_at": "TIMESTAMP",
        "capi_ctx": "JSON",
        "sheets_status": "VARCHAR(16)",
        "sheets_error": "TEXT",
    },
    # de onde veio o evento: botao, regra de palavra-chave ou primeiro contato
    "conversions": {"source": "VARCHAR(16)", "rule_id": "INTEGER"},
    # login do painel: base que ja existia ganha a tabela nova pelo create_all
    "users": {
        "name": "VARCHAR(120)",
        "last_login_at": "TIMESTAMP",
        "password_changed_at": "TIMESTAMP",
        # "Entrar com Facebook": id vinculado pelo proprio usuario
        "facebook_id": "VARCHAR(64)",
        # super admin (dono da plataforma)
        "is_super": "BOOLEAN",
    },
}

# coluna nova com valor obrigatorio: ALTER TABLE cria com NULL, e o backfill
# deixa a base antiga coerente com o default do modelo.
_BACKFILL: tuple[tuple[str, str, str], ...] = (
    ("wa_numbers", "channel", "'cloud'"),   # linha que ja existia e Cloud API
    ("conversions", "source", "'manual'"),
    ("contacts", "stage", "'novo'"),
    ("contacts", "origin", "'webhook'"),
    ("contacts", "unread_count", "0"),
    ("users", "role", "'user'"),
    # BOOLEAN: o literal precisa ser FALSE, nao 0 — o Postgres recusa o integer
    # (DatatypeMismatchError) e o SQLite aceita FALSE desde a 3.23.
    ("contacts", "last_message_from_me", "FALSE"),
    ("users", "is_super", "FALSE"),
)

# indices unicos que deixaram de ser unicos ao virar multi-numero
_DROP_INDEXES = ("ix_prospects_place_id",)


def _add_missing_columns(conn) -> None:
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    for table, columns in _COLUMNS.items():
        if table not in tables:
            continue  # create_all acabou de criar com tudo no lugar
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, sql_type in columns.items():
            if name in existing:
                continue
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
            log.info("migracao: %s.%s adicionada", table, name)


def _relax_unique_indexes(conn) -> None:
    """place_id passou a ser unico POR NUMERO, entao o indice unico global sai.

    O escopo por numero e garantido no import (`_import_results`), nao no banco:
    um indice composto exigiria recriar a tabela no SQLite.
    """
    inspector = inspect(conn)
    if "prospects" not in set(inspector.get_table_names()):
        return
    for index in inspector.get_indexes("prospects"):
        if index["name"] in _DROP_INDEXES and index.get("unique"):
            conn.execute(text(f'DROP INDEX {index["name"]}'))
            conn.execute(text(f'CREATE INDEX {index["name"]} ON prospects (place_id)'))
            log.info("migracao: indice %s deixou de ser unico", index["name"])


def _backfill(conn) -> None:
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    for table, column, value in _BACKFILL:
        if table not in tables:
            continue
        if column not in {c["name"] for c in inspector.get_columns(table)}:
            continue
        result = conn.execute(
            text(f"UPDATE {table} SET {column} = {value} WHERE {column} IS NULL")
        )
        if result.rowcount:
            log.info("migracao: %s.%s preenchida em %s linha(s)", table, column, result.rowcount)


def _contact_journey_index(conn) -> None:
    """A conversa acha a jornada pelo TL_ID: sem indice, cada mensagem varreria contacts."""
    inspector = inspect(conn)
    if "contacts" not in set(inspector.get_table_names()):
        return
    if "ix_contacts_transaction_id" not in {i["name"] for i in inspector.get_indexes("contacts")}:
        conn.execute(text("CREATE INDEX ix_contacts_transaction_id ON contacts (transaction_id)"))


# etapas do CRM antigo -> funil de atendimento. `atendendo` era so "o atendente
# respondeu": nao diz nada sobre qualificacao, entao volta a `novo` e o sinal
# fica em `first_response_at` (preenchido pelo backfill do app.funnel).
_STAGE_RENAMES = (("atendendo", "novo"), ("qualificado", "mql"), ("ganho", "fechado"))


def _rename_stages(conn) -> None:
    if "contacts" not in set(inspect(conn).get_table_names()):
        return
    for old, new in _STAGE_RENAMES:
        result = conn.execute(text("UPDATE contacts SET stage = :new WHERE stage = :old"), {"new": new, "old": old})
        if result.rowcount:
            log.info("migracao: %s conversa(s) de %s para %s", result.rowcount, old, new)
    # quem ja estava numa etapa ganha o marco dela (o funil conta por marco)
    for stage, column in (("mql", "mql_at"), ("fechado", "closed_at"), ("perdido", "lost_at")):
        conn.execute(
            text(
                f"UPDATE contacts SET {column} = COALESCE(stage_changed_at, created_at) "
                f"WHERE stage = :stage AND {column} IS NULL"
            ),
            {"stage": stage},
        )


def _user_facebook_index(conn) -> None:
    """O ALTER TABLE cria a coluna sem o indice unico que o modelo declara.

    Unico de verdade: dois usuarios com o mesmo Facebook fariam o login cair no
    primeiro que o banco devolvesse. NULL repetido continua permitido.
    """
    inspector = inspect(conn)
    if "users" not in set(inspector.get_table_names()):
        return
    if "ix_users_facebook_id" not in {i["name"] for i in inspector.get_indexes("users")}:
        conn.execute(text("CREATE UNIQUE INDEX ix_users_facebook_id ON users (facebook_id)"))


def _cloud_last_message(conn) -> None:
    """Conversa da Cloud API gravada antes de a ingestao manter o resumo do CRM.

    Sem `last_message_at` ela iria pro fim da lista, sem previa. Idempotente: so
    toca quem ainda nao tem o campo e tem mensagem gravada. A Cloud API so entrega
    o que o cliente manda, entao a ultima mensagem nunca e "minha".
    """
    tables = set(inspect(conn).get_table_names())
    if not {"contacts", "messages", "wa_numbers"} <= tables:
        return
    result = conn.execute(
        text(
            "UPDATE contacts SET "
            "last_message_at = (SELECT MAX(m.sent_at) FROM messages m WHERE m.contact_id = contacts.id), "
            "last_message_body = (SELECT m.body FROM messages m WHERE m.contact_id = contacts.id "
            "ORDER BY m.sent_at DESC, m.id DESC LIMIT 1), "
            "last_message_from_me = FALSE "
            "WHERE last_message_at IS NULL "
            "AND wa_number_id IN (SELECT id FROM wa_numbers WHERE channel = 'cloud') "
            "AND EXISTS (SELECT 1 FROM messages m WHERE m.contact_id = contacts.id)"
        )
    )
    if result.rowcount:
        log.info("migracao: ultima mensagem preenchida em %s conversa(s) da Cloud API", result.rowcount)


def upgrade(conn) -> None:
    _add_missing_columns(conn)
    _user_facebook_index(conn)
    _rename_stages(conn)
    _contact_journey_index(conn)
    _relax_unique_indexes(conn)
    _backfill(conn)
    _cloud_last_message(conn)
