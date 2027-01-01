"""Chat table integrity: AUTOINCREMENT, cascading message deletes, orphan report."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

ORPHAN_TABLE = "orphaned_messages"
ORPHAN_CONVERSATION_TABLE = "orphaned_conversations"
HIGH_WATER_TABLE = "chat_id_high_water"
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
        "SELECT m.id, m.conversation_id "
        "FROM messages m "
        "LEFT JOIN conversations c ON c.id = m.conversation_id "
        "WHERE c.id IS NULL "
        "ORDER BY m.id"
    )
    with engine.connect() as conn:
        rows = conn.execute(sql).mappings().all()
    return [dict(row) for row in rows]


def report_dangling_personas(engine: Engine) -> list[dict]:
    """Return conversations whose persona_id does not match a live persona.

    Read-only. A missing personas table treats every non-null persona_id as
    dangling.
    """
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables:
        return []
    if "personas" not in tables:
        sql = text(
            "SELECT id, user_id, persona_id FROM conversations "
            "WHERE persona_id IS NOT NULL ORDER BY id"
        )
    else:
        sql = text(
            "SELECT c.id, c.user_id, c.persona_id FROM conversations c "
            "LEFT JOIN personas p ON p.id = c.persona_id "
            "WHERE c.persona_id IS NOT NULL AND p.id IS NULL "
            "ORDER BY c.id"
        )
    with engine.connect() as conn:
        rows = conn.execute(sql).mappings().all()
    return [dict(row) for row in rows]


def report_orphaned_user_conversations(engine: Engine) -> list[dict]:
    """Return conversations whose owner no longer exists."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables or "users" not in tables:
        return []
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.id, c.user_id FROM conversations c "
                "LEFT JOIN users u ON u.id = c.user_id "
                "WHERE u.id IS NULL ORDER BY c.id"
            )
        ).mappings().all()
    return [dict(row) for row in rows]


def report_orphaned_user_messages(engine: Engine) -> list[dict]:
    """Return messages belonging to conversations whose owner no longer exists."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if not {"messages", "conversations", "users"}.issubset(tables):
        return []
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT m.id, m.conversation_id FROM messages m "
                "JOIN conversations c ON c.id = m.conversation_id "
                "LEFT JOIN users u ON u.id = c.user_id "
                "WHERE u.id IS NULL ORDER BY m.id"
            )
        ).mappings().all()
    return [dict(row) for row in rows]


def preflight_chat_integrity(engine: Engine) -> dict:
    """Read-only report used before migrating a copy of a live database."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    dialect = engine.dialect.name
    already = False
    if dialect == "sqlite" and "conversations" in tables and "messages" in tables:
        already = _sqlite_already_migrated(engine)
    fk_problems: list = []
    if dialect == "sqlite" and "conversations" in tables:
        with engine.connect() as conn:
            fk_problems = [
                tuple(row) for row in conn.execute(text("PRAGMA foreign_key_check"))
            ]
    return {
        "dialect": dialect,
        "already_migrated": already,
        "orphaned_messages": report_orphaned_messages(engine),
        "orphaned_user_conversations": report_orphaned_user_conversations(engine),
        "orphaned_user_messages": report_orphaned_user_messages(engine),
        "dangling_personas": report_dangling_personas(engine),
        "foreign_key_check": fk_problems,
    }


def migrate_chat_integrity(engine: Engine, *, dry_run: bool = False) -> dict | None:
    """Rebuild or alter chat tables so IDs are not reused and FKs cascade.

    Idempotent. Quarantines pre-existing orphaned messages into
    ``orphaned_messages`` instead of dropping them. Dangling
    ``conversations.persona_id`` values are set to NULL.

    When ``dry_run`` is true, returns the preflight report and changes nothing.
    """
    report = preflight_chat_integrity(engine)
    if dry_run:
        logger.info(
            "chat integrity dry-run: orphans=%s orphaned_user_conversations=%s "
            "orphaned_user_messages=%s dangling_personas=%s "
            "already_migrated=%s fk_problems=%s",
            len(report["orphaned_messages"]),
            len(report["orphaned_user_conversations"]),
            len(report["orphaned_user_messages"]),
            len(report["dangling_personas"]),
            report["already_migrated"],
            len(report["foreign_key_check"]),
        )
        return report
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables or "messages" not in tables:
        return None
    dialect = engine.dialect.name
    logger.info("chat integrity migration starting (%s)", dialect)
    if dialect == "sqlite":
        _migrate_sqlite(engine)
    elif dialect == "postgresql":
        _migrate_postgresql(engine)
    logger.info("chat integrity migration finished (%s)", dialect)
    return None


def _migrate_sqlite(engine: Engine) -> None:
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("BEGIN")
        try:
            if _sqlite_already_migrated_cursor(cursor):
                _repair_sqlite_chat(cursor)
            else:
                _sqlite_rebuild(cursor)
            _assert_sqlite_views_valid(cursor)
            _assert_sqlite_fk_ok(cursor)
            raw.commit()
        except Exception:
            raw.rollback()
            raise
    finally:
        try:
            raw.cursor().execute("PRAGMA foreign_keys=ON")
        finally:
            raw.close()


def _sqlite_already_migrated(engine: Engine) -> bool:
    with engine.connect() as conn:
        conv_sql = _sqlite_table_sql(conn, "conversations")
        msg_sql = _sqlite_table_sql(conn, "messages")
    conv_ok = "AUTOINCREMENT" in conv_sql.upper()
    msg_ok = "AUTOINCREMENT" in msg_sql.upper() and "ON DELETE CASCADE" in msg_sql.upper()
    return conv_ok and msg_ok


def _sqlite_already_migrated_cursor(cursor) -> bool:
    conv_sql = _cursor_table_sql(cursor, "conversations")
    msg_sql = _cursor_table_sql(cursor, "messages")
    conv_ok = "AUTOINCREMENT" in conv_sql.upper()
    msg_ok = "AUTOINCREMENT" in msg_sql.upper() and "ON DELETE CASCADE" in msg_sql.upper()
    return conv_ok and msg_ok


def _sqlite_table_sql(conn, name: str) -> str:
    row = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name"),
        {"name": name},
    ).first()
    return row[0] if row and row[0] else ""


def _cursor_table_sql(cursor, name: str) -> str:
    cursor.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    )
    row = cursor.fetchone()
    return row[0] if row and row[0] else ""


def _repair_sqlite_chat(cursor) -> None:
    _ensure_orphan_table_sqlite(cursor)
    _ensure_high_water_table_sqlite(cursor)
    _quarantine_unowned_conversations_sqlite(cursor)
    _quarantine_orphans_sqlite(cursor)
    _null_dangling_personas_sqlite(cursor)
    prior_conv = _read_sqlite_sequence(cursor, "conversations")
    prior_msg = _read_sqlite_sequence(cursor, "messages")
    _bump_conversation_sequence(cursor, prior_conv)
    _bump_message_sequence(cursor, prior_msg)


def _sqlite_rebuild(cursor) -> None:
    saved_objects = _sqlite_custom_objects(cursor, ("conversations", "messages"))
    cursor.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='view' ORDER BY rowid"
    )
    views = cursor.fetchall()
    cursor.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE type='trigger' AND sql IS NOT NULL"
    )
    triggers = cursor.fetchall()
    for _kind, name, _sql in triggers:
        cursor.execute(f'DROP TRIGGER "{name.replace(chr(34), chr(34) * 2)}"')
    for name, _sql in views:
        cursor.execute(f'DROP VIEW "{name.replace(chr(34), chr(34) * 2)}"')
    prior_conv = _read_sqlite_sequence(cursor, "conversations")
    prior_msg = _read_sqlite_sequence(cursor, "messages")
    _ensure_orphan_table_sqlite(cursor)
    _ensure_high_water_table_sqlite(cursor)
    _quarantine_unowned_conversations_sqlite(cursor)
    _quarantine_orphans_sqlite(cursor)
    _null_dangling_personas_sqlite(cursor)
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
    for _name, sql in views:
        cursor.execute(sql)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS ix_conversations_id ON conversations (id)"
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS ix_messages_id ON messages (id)")
    _replay_sqlite_objects(cursor, saved_objects)
    _replay_sqlite_objects(cursor, triggers)
    _bump_conversation_sequence(cursor, prior_conv)
    _bump_message_sequence(cursor, prior_msg)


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


def _ensure_high_water_table_sqlite(cursor) -> None:
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {HIGH_WATER_TABLE} (
            name TEXT NOT NULL PRIMARY KEY,
            max_id INTEGER NOT NULL
        )
        """
    )


def _ensure_orphan_conversation_table_sqlite(cursor) -> None:
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {ORPHAN_CONVERSATION_TABLE} (
            id INTEGER NOT NULL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            title VARCHAR NOT NULL,
            pinned BOOLEAN NOT NULL,
            created_at DATETIME,
            updated_at DATETIME,
            document_scope TEXT,
            persona_id INTEGER,
            quarantined_at DATETIME NOT NULL
        )
        """
    )


def _quarantine_unowned_conversations_sqlite(cursor) -> int:
    if not _cursor_table_exists(cursor, "users"):
        return 0
    _ensure_orphan_conversation_table_sqlite(cursor)
    _assert_no_sqlite_quarantine_collisions(
        cursor, ORPHAN_CONVERSATION_TABLE,
        "SELECT c.id FROM conversations c LEFT JOIN users u ON u.id=c.user_id "
        "WHERE u.id IS NULL",
    )
    _assert_no_sqlite_quarantine_collisions(
        cursor, ORPHAN_TABLE,
        "SELECT m.id FROM messages m JOIN conversations c ON c.id=m.conversation_id "
        "LEFT JOIN users u ON u.id=c.user_id WHERE u.id IS NULL",
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    cursor.execute(
        f"""
        INSERT INTO {ORPHAN_CONVERSATION_TABLE} (
            id, user_id, title, pinned, created_at, updated_at, document_scope,
            persona_id, quarantined_at
        )
        SELECT c.id, c.user_id, c.title, c.pinned, c.created_at, c.updated_at,
               c.document_scope, c.persona_id, ?
        FROM conversations c
        LEFT JOIN users u ON u.id = c.user_id
        WHERE u.id IS NULL
        """,
        (now,),
    )
    quarantined = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    cursor.execute(
        f"""
        INSERT INTO {ORPHAN_TABLE} (
            id, conversation_id, role, content, sources, created_at, quarantined_at
        )
        SELECT m.id, m.conversation_id, m.role, m.content, m.sources, m.created_at, ?
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        LEFT JOIN users u ON u.id = c.user_id
        WHERE u.id IS NULL
        """,
        (now,),
    )
    quarantined_messages = (
        cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    )
    cursor.execute(
        """
        DELETE FROM messages
        WHERE conversation_id IN (
            SELECT c.id FROM conversations c
            LEFT JOIN users u ON u.id = c.user_id
            WHERE u.id IS NULL
        )
        """
    )
    cursor.execute(
        """
        DELETE FROM conversations
        WHERE user_id NOT IN (SELECT id FROM users)
        """
    )
    if quarantined or quarantined_messages:
        logger.warning(
            "quarantined %s conversation(s) and %s message(s) with missing user owners",
            quarantined,
            quarantined_messages,
        )
    return quarantined


def _quarantine_orphans_sqlite(cursor) -> int:
    _assert_no_sqlite_quarantine_collisions(
        cursor, ORPHAN_TABLE,
        "SELECT m.id FROM messages m LEFT JOIN conversations c "
        "ON c.id=m.conversation_id WHERE c.id IS NULL",
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    cursor.execute(
        f"""
        INSERT INTO {ORPHAN_TABLE} (
            id, conversation_id, role, content, sources, created_at, quarantined_at
        )
        SELECT m.id, m.conversation_id, m.role, m.content, m.sources, m.created_at, ?
        FROM messages m
        LEFT JOIN conversations c ON c.id = m.conversation_id
        WHERE c.id IS NULL
        """,
        (now,),
    )
    quarantined = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    cursor.execute(
        """
        DELETE FROM messages
        WHERE conversation_id NOT IN (SELECT id FROM conversations)
        """
    )
    if quarantined:
        logger.warning("quarantined %s orphaned message(s)", quarantined)
    return quarantined


def _assert_no_sqlite_quarantine_collisions(cursor, table: str, candidates: str) -> None:
    cursor.execute(
        f"SELECT q.id FROM {table} q JOIN ({candidates}) source ON source.id=q.id LIMIT 1"
    )
    row = cursor.fetchone()
    if row:
        raise RuntimeError(f"quarantine ID collision in {table}: {row[0]}")


def _null_dangling_personas_sqlite(cursor) -> int:
    if not _cursor_table_exists(cursor, "conversations"):
        return 0
    if _cursor_table_exists(cursor, "personas"):
        cursor.execute(
            """
            SELECT id, persona_id FROM conversations
            WHERE persona_id IS NOT NULL
              AND persona_id NOT IN (SELECT id FROM personas)
            """
        )
        dangling = cursor.fetchall()
        cursor.executemany(
            "UPDATE conversations SET persona_id = NULL WHERE id = ?",
            [(conversation_id,) for conversation_id, _ in dangling],
        )
    else:
        cursor.execute(
            "SELECT id, persona_id FROM conversations WHERE persona_id IS NOT NULL"
        )
        dangling = cursor.fetchall()
        cursor.executemany(
            "UPDATE conversations SET persona_id = NULL WHERE id = ?",
            [(conversation_id,) for conversation_id, _ in dangling],
        )
    for conversation_id, persona_id in dangling:
        logger.warning(
            "cleared dangling persona: conversation_id=%s persona_id=%s",
            conversation_id,
            persona_id,
        )
    return len(dangling)


def _assert_sqlite_fk_ok(cursor) -> None:
    cursor.execute("PRAGMA foreign_key_check")
    problems = cursor.fetchall()
    if problems:
        raise RuntimeError(
            f"foreign key check failed during chat migration: {problems}"
        )


def _assert_sqlite_views_valid(cursor) -> None:
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='view' "
        "AND instr(lower(sql), '_old_chat_integrity') > 0"
    )
    views = cursor.fetchall()
    if views:
        raise RuntimeError(f"views reference old chat tables: {views}")


def _sqlite_custom_objects(cursor, tables: tuple[str, ...]) -> list[tuple]:
    placeholders = ", ".join("?" for _ in tables)
    cursor.execute(
        "SELECT type, name, sql FROM sqlite_master "
        f"WHERE tbl_name IN ({placeholders}) "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL",
        tables,
    )
    return list(cursor.fetchall())


def _replay_sqlite_objects(cursor, objects: list[tuple]) -> None:
    for _kind, name, sql in objects:
        if not sql:
            continue
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE name=?",
            (name,),
        )
        if cursor.fetchone():
            continue
        cursor.execute(sql)


def _cursor_table_exists(cursor, name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    )
    return cursor.fetchone() is not None


def _read_sqlite_sequence(cursor, name: str) -> int:
    if not _cursor_table_exists(cursor, "sqlite_sequence"):
        return 0
    cursor.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (name,))
    row = cursor.fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])


def _read_high_water_sqlite(cursor, name: str) -> int:
    if not _cursor_table_exists(cursor, HIGH_WATER_TABLE):
        return 0
    cursor.execute(
        f"SELECT max_id FROM {HIGH_WATER_TABLE} WHERE name=?",
        (name,),
    )
    row = cursor.fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])


def _raise_high_water_sqlite(cursor, name: str, value: int) -> None:
    _ensure_high_water_table_sqlite(cursor)
    current = _read_high_water_sqlite(cursor, name)
    if value <= current:
        return
    cursor.execute(
        f"SELECT 1 FROM {HIGH_WATER_TABLE} WHERE name=?",
        (name,),
    )
    if cursor.fetchone() is None:
        cursor.execute(
            f"INSERT INTO {HIGH_WATER_TABLE}(name, max_id) VALUES (?, ?)",
            (name, value),
        )
        return
    cursor.execute(
        f"UPDATE {HIGH_WATER_TABLE} SET max_id=? WHERE name=? AND max_id < ?",
        (value, name, value),
    )


def _bump_conversation_sequence(cursor, prior_seq: int) -> None:
    max_id = prior_seq
    max_id = max(max_id, _read_high_water_sqlite(cursor, "conversations"))
    cursor.execute("SELECT COALESCE(MAX(id), 0) FROM conversations")
    max_id = max(max_id, cursor.fetchone()[0] or 0)
    if _cursor_table_exists(cursor, ORPHAN_TABLE):
        cursor.execute(
            f"SELECT COALESCE(MAX(conversation_id), 0) FROM {ORPHAN_TABLE}"
        )
        max_id = max(max_id, cursor.fetchone()[0] or 0)
    if _cursor_table_exists(cursor, ORPHAN_CONVERSATION_TABLE):
        cursor.execute(
            f"SELECT COALESCE(MAX(id), 0) FROM {ORPHAN_CONVERSATION_TABLE}"
        )
        max_id = max(max_id, cursor.fetchone()[0] or 0)
    if _cursor_table_exists(cursor, "audit_events"):
        cursor.execute(
            """
            SELECT COALESCE(MAX(CAST(resource_id AS INTEGER)), 0)
            FROM audit_events
            WHERE resource_type = 'conversation'
              AND resource_id IS NOT NULL
              AND CAST(resource_id AS TEXT) GLOB '[0-9]*'
            """
        )
        max_id = max(max_id, cursor.fetchone()[0] or 0)
    _write_sqlite_sequence(cursor, "conversations", max_id)
    _raise_high_water_sqlite(cursor, "conversations", max_id)


def _bump_message_sequence(cursor, prior_seq: int) -> None:
    max_id = prior_seq
    max_id = max(max_id, _read_high_water_sqlite(cursor, "messages"))
    cursor.execute("SELECT COALESCE(MAX(id), 0) FROM messages")
    max_id = max(max_id, cursor.fetchone()[0] or 0)
    if _cursor_table_exists(cursor, ORPHAN_TABLE):
        cursor.execute(f"SELECT COALESCE(MAX(id), 0) FROM {ORPHAN_TABLE}")
        max_id = max(max_id, cursor.fetchone()[0] or 0)
    max_id = max(max_id, _max_chat_query_message_id(cursor))
    _write_sqlite_sequence(cursor, "messages", max_id)
    _raise_high_water_sqlite(cursor, "messages", max_id)


def raise_chat_id_high_water(conn, name: str, value: int) -> None:
    """Raise the persisted high-water mark. Never lowers it."""
    if value <= 0:
        return
    if not inspect(conn).has_table(HIGH_WATER_TABLE):
        return
    conn.execute(
        text(
            f"INSERT INTO {HIGH_WATER_TABLE}(name, max_id) VALUES (:name, :max_id) "
            "ON CONFLICT(name) DO UPDATE SET max_id=excluded.max_id "
            f"WHERE {HIGH_WATER_TABLE}.max_id < excluded.max_id"
        ),
        {"name": name, "max_id": value},
    )


def _max_chat_query_message_id(cursor) -> int:
    if not _cursor_table_exists(cursor, "audit_events"):
        return 0
    cursor.execute(
        "SELECT detail FROM audit_events WHERE action = 'chat.query' "
        "AND detail IS NOT NULL"
    )
    max_id = 0
    for (detail,) in cursor.fetchall():
        try:
            message_id = json.loads(detail).get("message_id")
        except (TypeError, ValueError, AttributeError):
            continue
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            max_id = max(max_id, message_id)
    return max_id


def _write_sqlite_sequence(cursor, seq_name: str, max_id: int) -> None:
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


def _migrate_postgresql(engine: Engine) -> None:
    _null_dangling_personas_postgresql(engine)
    _quarantine_unowned_conversations_postgresql(engine)
    _quarantine_orphans_postgresql(engine)
    _seed_postgresql_high_water(engine)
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
    if needs_cascade:
        with engine.begin() as conn:
            if constraint_name:
                conn.execute(
                    text(f'ALTER TABLE messages DROP CONSTRAINT "{constraint_name}"')
                )
            conn.execute(
                text(
                    "ALTER TABLE messages "
                    "ADD CONSTRAINT messages_conversation_id_fkey "
                    "FOREIGN KEY (conversation_id) REFERENCES conversations(id) "
                    "ON DELETE CASCADE"
                )
            )


def _null_dangling_personas_postgresql(engine: Engine) -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables:
        return
    with engine.begin() as conn:
        if "personas" in tables:
            dangling = conn.execute(
                text(
                    """
                    SELECT c.id, c.persona_id FROM conversations c
                    LEFT JOIN personas p ON p.id = c.persona_id
                    WHERE c.persona_id IS NOT NULL AND p.id IS NULL
                    ORDER BY c.id
                    """
                )
            ).all()
            result = conn.execute(
                text(
                    """
                    UPDATE conversations
                    SET persona_id = NULL
                    WHERE persona_id IS NOT NULL
                      AND persona_id NOT IN (SELECT id FROM personas)
                    """
                )
            )
        else:
            dangling = conn.execute(
                text(
                    "SELECT id, persona_id FROM conversations "
                    "WHERE persona_id IS NOT NULL ORDER BY id"
                )
            ).all()
            result = conn.execute(
                text(
                    "UPDATE conversations SET persona_id = NULL "
                    "WHERE persona_id IS NOT NULL"
                )
            )
        if result.rowcount:
            for conversation_id, persona_id in dangling:
                logger.warning(
                    "cleared dangling persona: conversation_id=%s persona_id=%s",
                    conversation_id,
                    persona_id,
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
        _assert_no_postgresql_quarantine_collisions(
            conn, ORPHAN_TABLE,
            "SELECT m.id FROM messages m LEFT JOIN conversations c "
            "ON c.id=m.conversation_id WHERE c.id IS NULL",
        )
        quarantined = conn.execute(
            text(
                f"""
                INSERT INTO {ORPHAN_TABLE} (
                    id, conversation_id, role, content, sources, created_at, quarantined_at
                )
                SELECT m.id, m.conversation_id, m.role, m.content, m.sources, m.created_at, :now
                FROM messages m
                LEFT JOIN conversations c ON c.id = m.conversation_id
                WHERE c.id IS NULL
                """
            ),
            {"now": now},
        ).rowcount or 0
        conn.execute(
            text(
                """
                DELETE FROM messages
                WHERE conversation_id NOT IN (SELECT id FROM conversations)
                """
            )
        )
        if quarantined:
            logger.warning("quarantined %s orphaned message(s)", quarantined)


def _quarantine_unowned_conversations_postgresql(engine: Engine) -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if not {"conversations", "messages", "users"}.issubset(tables):
        return
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {ORPHAN_CONVERSATION_TABLE} (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    title VARCHAR NOT NULL,
                    pinned BOOLEAN NOT NULL,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP,
                    document_scope TEXT,
                    persona_id INTEGER,
                    quarantined_at TIMESTAMP NOT NULL
                )
                """
            )
        )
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
        _assert_no_postgresql_quarantine_collisions(
            conn, ORPHAN_CONVERSATION_TABLE,
            "SELECT c.id FROM conversations c LEFT JOIN users u ON u.id=c.user_id "
            "WHERE u.id IS NULL",
        )
        _assert_no_postgresql_quarantine_collisions(
            conn, ORPHAN_TABLE,
            "SELECT m.id FROM messages m JOIN conversations c ON c.id=m.conversation_id "
            "LEFT JOIN users u ON u.id=c.user_id WHERE u.id IS NULL",
        )
        conversations = conn.execute(
            text(
                f"""
                INSERT INTO {ORPHAN_CONVERSATION_TABLE} (
                    id, user_id, title, pinned, created_at, updated_at,
                    document_scope, persona_id, quarantined_at
                )
                SELECT c.id, c.user_id, c.title, c.pinned, c.created_at,
                       c.updated_at, c.document_scope, c.persona_id, :now
                FROM conversations c
                LEFT JOIN users u ON u.id = c.user_id
                WHERE u.id IS NULL
                """
            ),
            {"now": now},
        ).rowcount or 0
        quarantined_messages = conn.execute(
            text(
                f"""
                INSERT INTO {ORPHAN_TABLE} (
                    id, conversation_id, role, content, sources, created_at,
                    quarantined_at
                )
                SELECT m.id, m.conversation_id, m.role, m.content, m.sources,
                       m.created_at, :now
                FROM messages m
                JOIN conversations c ON c.id = m.conversation_id
                LEFT JOIN users u ON u.id = c.user_id
                WHERE u.id IS NULL
                """
            ),
            {"now": now},
        ).rowcount or 0
        conn.execute(
            text(
                """
                DELETE FROM messages
                WHERE conversation_id IN (
                    SELECT c.id FROM conversations c
                    LEFT JOIN users u ON u.id = c.user_id
                    WHERE u.id IS NULL
                )
                """
            )
        )
        conn.execute(
            text(
                "DELETE FROM conversations "
                "WHERE user_id NOT IN (SELECT id FROM users)"
            )
        )
        if conversations or quarantined_messages:
            logger.warning(
                "quarantined %s conversation(s) and %s message(s) with missing user owners",
                conversations,
                quarantined_messages,
            )


def _assert_no_postgresql_quarantine_collisions(conn, table: str, candidates: str) -> None:
    row = conn.execute(
        text(f"SELECT q.id FROM {table} q JOIN ({candidates}) source ON source.id=q.id LIMIT 1")
    ).first()
    if row:
        raise RuntimeError(f"quarantine ID collision in {table}: {row[0]}")


def _seed_postgresql_high_water(engine: Engine) -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables or "messages" not in tables:
        return
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {HIGH_WATER_TABLE} (
                    name VARCHAR(32) PRIMARY KEY,
                    max_id INTEGER NOT NULL
                )
                """
            )
        )
        live_tables = set(inspect(engine).get_table_names())
        conv_max = conn.execute(
            text("SELECT COALESCE(MAX(id), 0) FROM conversations")
        ).scalar() or 0
        msg_max = conn.execute(
            text("SELECT COALESCE(MAX(id), 0) FROM messages")
        ).scalar() or 0
        orphan_msg = 0
        orphan_conv = 0
        if ORPHAN_TABLE in live_tables:
            orphan_msg = conn.execute(
                text(f"SELECT COALESCE(MAX(id), 0) FROM {ORPHAN_TABLE}")
            ).scalar() or 0
            orphan_conv = conn.execute(
                text(
                    f"SELECT COALESCE(MAX(conversation_id), 0) FROM {ORPHAN_TABLE}"
                )
            ).scalar() or 0
        if ORPHAN_CONVERSATION_TABLE in live_tables:
            orphan_conv = max(
                orphan_conv,
                conn.execute(
                    text(
                        f"SELECT COALESCE(MAX(id), 0) FROM {ORPHAN_CONVERSATION_TABLE}"
                    )
                ).scalar()
                or 0,
            )
        audit_conv = 0
        audit_msg = 0
        if "audit_events" in tables:
            audit_conv = conn.execute(
                text(
                    """
                    SELECT COALESCE(MAX(resource_id), 0) FROM audit_events
                    WHERE resource_type = 'conversation'
                      AND resource_id IS NOT NULL
                    """
                )
            ).scalar() or 0
            details = [
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT detail FROM audit_events "
                        "WHERE action='chat.query' AND detail IS NOT NULL"
                    )
                )
            ]
            audit_msg = _max_chat_query_message_id_from_details(details)
        _raise_high_water_postgresql(
            conn,
            "conversations",
            max(int(conv_max), int(orphan_conv), int(audit_conv)),
        )
        _raise_high_water_postgresql(
            conn,
            "messages",
            max(int(msg_max), int(orphan_msg), int(audit_msg)),
        )


def _max_chat_query_message_id_from_details(details) -> int:
    max_id = 0
    for detail in details:
        try:
            payload = json.loads(detail) if not isinstance(detail, dict) else detail
            message_id = payload.get("message_id")
        except (TypeError, ValueError, AttributeError):
            continue
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            max_id = max(max_id, message_id)
    return max_id


def _raise_high_water_postgresql(conn, name: str, value: int) -> None:
    current = conn.execute(
        text(f"SELECT max_id FROM {HIGH_WATER_TABLE} WHERE name=:name"),
        {"name": name},
    ).scalar()
    if current is None:
        conn.execute(
            text(
                f"INSERT INTO {HIGH_WATER_TABLE}(name, max_id) "
                "VALUES (:name, :max_id)"
            ),
            {"name": name, "max_id": value},
        )
        return
    if int(current) < value:
        conn.execute(
            text(
                f"UPDATE {HIGH_WATER_TABLE} SET max_id=:max_id "
                "WHERE name=:name AND max_id < :max_id"
            ),
            {"name": name, "max_id": value},
        )
