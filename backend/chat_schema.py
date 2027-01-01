"""Chat table integrity: AUTOINCREMENT, cascading message deletes, orphan report."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

ORPHAN_TABLE = "orphaned_messages"
CONVERSATION_COLUMNS = (
    "id",
    "user_id",
    "title",
    "pinned",
    "created_at",
    "updated_at",
    "document_scope",
    "persona_id",
)
MESSAGE_COLUMNS = (
    "id",
    "conversation_id",
    "role",
    "content",
    "sources",
    "created_at",
)


def report_orphaned_messages(engine: Engine) -> list[dict]:
    """Return messages whose conversation_id does not match a live conversation.

    Read-only. Callers decide whether to quarantine or clean up.
    """
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "messages" not in tables or "conversations" not in tables:
        return []
    sql = text(
        "SELECT m.id, m.conversation_id, m.role, m.content, m.sources, m.created_at "
        "FROM messages m "
        "LEFT JOIN conversations c ON c.id = m.conversation_id "
        "WHERE c.id IS NULL "
        "ORDER BY m.id"
    )
    with engine.connect() as conn:
        rows = conn.execute(sql).mappings().all()
    return [dict(row) for row in rows]


def migrate_chat_integrity(engine: Engine) -> None:
    """Rebuild or alter chat tables so IDs are not reused and FKs cascade.

    Idempotent. Quarantines pre-existing orphaned messages into
    ``orphaned_messages`` instead of dropping them.
    """
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables or "messages" not in tables:
        return
    dialect = engine.dialect.name
    if dialect == "sqlite":
        _migrate_sqlite(engine)
        return
    if dialect == "postgresql":
        _migrate_postgresql(engine)


def _migrate_sqlite(engine: Engine) -> None:
    if _sqlite_already_migrated(engine):
        _quarantine_orphans(engine)
        return
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("BEGIN")
        try:
            _sqlite_rebuild(cursor)
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA foreign_key_check")
        problems = cursor.fetchall()
        if problems:
            raise RuntimeError(f"foreign key check failed after chat migration: {problems}")
    finally:
        raw.close()


def _sqlite_already_migrated(engine: Engine) -> bool:
    with engine.connect() as conn:
        conv_sql = _sqlite_table_sql(conn, "conversations")
        msg_sql = _sqlite_table_sql(conn, "messages")
    conv_ok = "AUTOINCREMENT" in conv_sql.upper()
    msg_ok = "AUTOINCREMENT" in msg_sql.upper() and "ON DELETE CASCADE" in msg_sql.upper()
    return conv_ok and msg_ok


def _sqlite_table_sql(conn, name: str) -> str:
    row = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name"),
        {"name": name},
    ).first()
    return row[0] if row and row[0] else ""


def _sqlite_rebuild(cursor) -> None:
    _ensure_orphan_table_sqlite(cursor)
    _quarantine_orphans_sqlite(cursor)
    cursor.execute("ALTER TABLE messages RENAME TO messages_old_chat_integrity")
    cursor.execute("ALTER TABLE conversations RENAME TO conversations_old_chat_integrity")
    cursor.execute(_sqlite_conversations_ddl())
    cursor.execute(_sqlite_messages_ddl())
    conv_cols = ", ".join(CONVERSATION_COLUMNS)
    msg_cols = ", ".join(MESSAGE_COLUMNS)
    cursor.execute(
        f"INSERT INTO conversations ({conv_cols}) "
        f"SELECT {conv_cols} FROM conversations_old_chat_integrity"
    )
    cursor.execute(
        f"INSERT INTO messages ({msg_cols}) "
        f"SELECT {msg_cols} FROM messages_old_chat_integrity"
    )
    cursor.execute("DROP TABLE messages_old_chat_integrity")
    cursor.execute("DROP TABLE conversations_old_chat_integrity")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS ix_conversations_id ON conversations (id)"
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS ix_messages_id ON messages (id)")
    _bump_sqlite_sequence(cursor, "conversations", "conversations")
    _bump_sqlite_sequence(cursor, "messages", "messages", extra_table=ORPHAN_TABLE)


def _sqlite_conversations_ddl() -> str:
    return """
        CREATE TABLE conversations (
            id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title VARCHAR NOT NULL,
            pinned BOOLEAN NOT NULL,
            created_at DATETIME,
            updated_at DATETIME,
            document_scope TEXT,
            persona_id INTEGER,
            FOREIGN KEY(user_id) REFERENCES users (id),
            FOREIGN KEY(persona_id) REFERENCES personas (id) ON DELETE SET NULL
        )
    """


def _sqlite_messages_ddl() -> str:
    return """
        CREATE TABLE messages (
            id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            role VARCHAR NOT NULL,
            content TEXT NOT NULL,
            sources TEXT,
            created_at DATETIME,
            FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
        )
    """


def _ensure_orphan_table_sqlite(cursor) -> None:
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {ORPHAN_TABLE} (
            id INTEGER NOT NULL PRIMARY KEY,
            conversation_id INTEGER NOT NULL,
            role VARCHAR NOT NULL,
            content TEXT NOT NULL,
            sources TEXT,
            created_at DATETIME,
            quarantined_at DATETIME NOT NULL
        )
        """
    )


def _quarantine_orphans_sqlite(cursor) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    cursor.execute(
        f"""
        INSERT OR IGNORE INTO {ORPHAN_TABLE} (
            id, conversation_id, role, content, sources, created_at, quarantined_at
        )
        SELECT m.id, m.conversation_id, m.role, m.content, m.sources, m.created_at, ?
        FROM messages m
        LEFT JOIN conversations c ON c.id = m.conversation_id
        WHERE c.id IS NULL
        """,
        (now,),
    )
    cursor.execute(
        """
        DELETE FROM messages
        WHERE conversation_id NOT IN (SELECT id FROM conversations)
        """
    )


def _bump_sqlite_sequence(cursor, table: str, seq_name: str, extra_table: str | None = None) -> None:
    cursor.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}")
    max_id = cursor.fetchone()[0] or 0
    if extra_table:
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (extra_table,),
        )
        if cursor.fetchone():
            cursor.execute(f"SELECT COALESCE(MAX(id), 0) FROM {extra_table}")
            max_id = max(max_id, cursor.fetchone()[0] or 0)
    cursor.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (seq_name,))
    row = cursor.fetchone()
    if row is None:
        cursor.execute(
            "INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)",
            (seq_name, max_id),
        )
        return
    if (row[0] or 0) < max_id:
        cursor.execute(
            "UPDATE sqlite_sequence SET seq=? WHERE name=?",
            (max_id, seq_name),
        )


def _quarantine_orphans(engine: Engine) -> None:
    dialect = engine.dialect.name
    if dialect == "sqlite":
        raw = engine.raw_connection()
        try:
            cursor = raw.cursor()
            cursor.execute("PRAGMA foreign_keys=OFF")
            _ensure_orphan_table_sqlite(cursor)
            _quarantine_orphans_sqlite(cursor)
            raw.commit()
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            raw.close()
        return
    if dialect == "postgresql":
        _quarantine_orphans_postgresql(engine)


def _migrate_postgresql(engine: Engine) -> None:
    _quarantine_orphans_postgresql(engine)
    inspector = inspect(engine)
    fks = inspector.get_foreign_keys("messages")
    needs_cascade = True
    constraint_name = None
    for fk in fks:
        if fk.get("constrained_columns") == ["conversation_id"]:
            constraint_name = fk.get("name")
            ondelete = (fk.get("options") or {}).get("ondelete", "")
            if str(ondelete).upper() == "CASCADE":
                needs_cascade = False
            break
    if not needs_cascade:
        return
    with engine.begin() as conn:
        if constraint_name:
            conn.execute(text(f'ALTER TABLE messages DROP CONSTRAINT "{constraint_name}"'))
        conn.execute(
            text(
                "ALTER TABLE messages "
                "ADD CONSTRAINT messages_conversation_id_fkey "
                "FOREIGN KEY (conversation_id) REFERENCES conversations(id) "
                "ON DELETE CASCADE"
            )
        )


def _quarantine_orphans_postgresql(engine: Engine) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {ORPHAN_TABLE} (
                    id INTEGER PRIMARY KEY,
                    conversation_id INTEGER NOT NULL,
                    role VARCHAR NOT NULL,
                    content TEXT NOT NULL,
                    sources TEXT,
                    created_at TIMESTAMP,
                    quarantined_at TIMESTAMP NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                f"""
                INSERT INTO {ORPHAN_TABLE} (
                    id, conversation_id, role, content, sources, created_at, quarantined_at
                )
                SELECT m.id, m.conversation_id, m.role, m.content, m.sources, m.created_at, :now
                FROM messages m
                LEFT JOIN conversations c ON c.id = m.conversation_id
                WHERE c.id IS NULL
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {"now": now},
        )
        conn.execute(
            text(
                """
                DELETE FROM messages
                WHERE conversation_id NOT IN (SELECT id FROM conversations)
                """
            )
        )
