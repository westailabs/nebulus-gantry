"""Migration tests for conversation/message AUTOINCREMENT and cascading FKs."""
import os
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.chat_schema import (  # noqa: E402
    migrate_chat_integrity,
    report_orphaned_messages,
)
from backend.database import Base, get_engine  # noqa: E402
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.user import User  # noqa: E402, F401
import backend.models  # noqa: E402, F401


OLD_CONVERSATIONS = """
CREATE TABLE conversations (
    id INTEGER NOT NULL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    title VARCHAR NOT NULL,
    pinned BOOLEAN NOT NULL,
    created_at DATETIME,
    updated_at DATETIME,
    document_scope TEXT,
    persona_id INTEGER,
    FOREIGN KEY(user_id) REFERENCES users (id)
)
"""

OLD_MESSAGES = """
CREATE TABLE messages (
    id INTEGER NOT NULL PRIMARY KEY,
    conversation_id INTEGER NOT NULL,
    role VARCHAR NOT NULL,
    content TEXT NOT NULL,
    sources TEXT,
    created_at DATETIME
)
"""


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _legacy_sqlite(path):
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("DROP TABLE IF EXISTS messages"))
        conn.execute(text("DROP TABLE IF EXISTS conversations"))
        conn.execute(text(OLD_CONVERSATIONS))
        conn.execute(text(OLD_MESSAGES))
        conn.execute(
            text(
                "INSERT INTO users (email, password_hash, display_name, role, created_at) "
                "VALUES ('alice@example.com', 'x', 'Alice', 'user', :now), "
                "('bob@example.com', 'x', 'Bob', 'user', :now)"
            ),
            {"now": _now()},
        )
        users = conn.execute(text("SELECT id, email FROM users")).all()
        by_email = {email: user_id for user_id, email in users}
        conn.execute(
            text(
                "INSERT INTO conversations "
                "(id, user_id, title, pinned, created_at, updated_at, document_scope, persona_id) "
                "VALUES (1, :alice, 'Alice thread', 1, :now, :now, :scope, NULL), "
                "(2, :bob, 'Bob thread', 0, :now, :now, NULL, NULL)"
            ),
            {
                "alice": by_email["alice@example.com"],
                "bob": by_email["bob@example.com"],
                "now": _now(),
                "scope": '[{"type":"document","id":3}]',
            },
        )
        conn.execute(
            text(
                "INSERT INTO messages (id, conversation_id, role, content, sources, created_at) "
                "VALUES (1, 1, 'user', 'alice secret', NULL, :now), "
                "(2, 1, 'assistant', 'alice reply', '[1]', :now), "
                "(3, 2, 'user', 'bob secret', NULL, :now), "
                "(9, 99, 'user', 'orphaned leftover', NULL, :now)"
            ),
            {"now": _now()},
        )
    return engine


def test_sqlite_connections_enable_foreign_keys(tmp_path):
    engine = get_engine(f"sqlite:///{tmp_path / 'fk.db'}")
    with engine.connect() as conn:
        enabled = conn.execute(text("PRAGMA foreign_keys")).scalar()
    engine.dispose()
    assert enabled == 1


def test_report_orphaned_messages_is_read_only(tmp_path):
    engine = _legacy_sqlite(tmp_path / "legacy.db")
    orphans = report_orphaned_messages(engine)
    assert len(orphans) == 1
    assert orphans[0]["content"] == "orphaned leftover"
    with engine.connect() as conn:
        remaining = conn.execute(text("SELECT COUNT(*) FROM messages")).scalar()
    engine.dispose()
    assert remaining == 4


def test_sqlite_migration_keeps_live_rows_and_quarantines_orphans(tmp_path):
    db_path = tmp_path / "legacy.db"
    engine = _legacy_sqlite(db_path)
    migrate_chat_integrity(engine)

    with engine.connect() as conn:
        conv_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
        msg_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='messages'")
        ).scalar()
        conversations = conn.execute(
            text("SELECT id, title, pinned, document_scope FROM conversations ORDER BY id")
        ).all()
        messages = conn.execute(
            text("SELECT id, conversation_id, content FROM messages ORDER BY id")
        ).all()
        orphans = conn.execute(
            text("SELECT id, content FROM orphaned_messages")
        ).all()
        fk = conn.execute(text("PRAGMA foreign_key_list(messages)")).mappings().all()

    assert "AUTOINCREMENT" in conv_sql.upper()
    assert "AUTOINCREMENT" in msg_sql.upper()
    assert conversations == [
        (1, "Alice thread", 1, '[{"type":"document","id":3}]'),
        (2, "Bob thread", 0, None),
    ]
    assert messages == [
        (1, 1, "alice secret"),
        (2, 1, "alice reply"),
        (3, 2, "bob secret"),
    ]
    assert orphans == [(9, "orphaned leftover")]
    assert any(row["on_delete"].upper() == "CASCADE" for row in fk)
    assert report_orphaned_messages(engine) == []

    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        session.add(Conversation(user_id=1, title="after migrate", pinned=False))
        session.commit()
        new_id = session.query(Conversation).filter_by(title="after migrate").one().id
        assert new_id > 2
        session.query(Conversation).filter_by(id=1).delete()
        session.commit()
        leftover = session.query(Message).filter_by(conversation_id=1).count()
        assert leftover == 0
        session.add(Conversation(user_id=1, title="no reuse", pinned=False))
        session.commit()
        reused = session.query(Conversation).filter_by(title="no reuse").one().id
        assert reused != 1
    finally:
        session.close()
        engine.dispose()


def test_new_sqlite_schema_does_not_reuse_deleted_ids(tmp_path):
    engine = get_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    Base.metadata.create_all(bind=engine)
    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        user = User(
            email="fresh@example.com",
            password_hash="x",
            display_name="Fresh",
            role="user",
        )
        session.add(user)
        session.commit()
        conv = Conversation(user_id=user.id, title="one", pinned=False)
        session.add(conv)
        session.commit()
        first_id = conv.id
        session.add(Message(conversation_id=first_id, role="user", content="hi"))
        session.commit()
        first_msg = session.query(Message).one().id
        session.delete(conv)
        session.commit()
        replacement = Conversation(user_id=user.id, title="two", pinned=False)
        session.add(replacement)
        session.commit()
        session.add(Message(conversation_id=replacement.id, role="user", content="again"))
        session.commit()
        assert replacement.id != first_id
        assert session.query(Message).one().id != first_msg
    finally:
        session.close()
        engine.dispose()


def _postgres_url():
    return os.environ.get("GANTRY_TEST_POSTGRES_URL", "").strip()


@pytest.mark.skipif(not _postgres_url(), reason="GANTRY_TEST_POSTGRES_URL is not set")
def test_postgresql_migration_cascades_and_quarantines_orphans():
    url = _postgres_url()
    engine = create_engine(url)
    try:
        Base.metadata.drop_all(bind=engine)
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS orphaned_messages"))
        Base.metadata.create_all(bind=engine)
        inspector = inspect(engine)
        fks = inspector.get_foreign_keys("messages")
        for fk in fks:
            if fk.get("constrained_columns") == ["conversation_id"] and fk.get("name"):
                with engine.begin() as conn:
                    conn.execute(text(f'ALTER TABLE messages DROP CONSTRAINT "{fk["name"]}"'))
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name, role) "
                    "VALUES ('pg@example.com', 'x', 'Pat', 'user')"
                )
            )
            user_id = conn.execute(text("SELECT id FROM users WHERE email='pg@example.com'")).scalar()
            conn.execute(
                text(
                    "INSERT INTO conversations (user_id, title, pinned) "
                    "VALUES (:uid, 'PG thread', false)"
                ),
                {"uid": user_id},
            )
            conv_id = conn.execute(text("SELECT id FROM conversations")).scalar()
            conn.execute(
                text(
                    "INSERT INTO messages (conversation_id, role, content) "
                    "VALUES (:cid, 'user', 'kept'), (99999, 'user', 'orphan pg')"
                ),
                {"cid": conv_id},
            )
        migrate_chat_integrity(engine)
        with engine.connect() as conn:
            kept = conn.execute(text("SELECT content FROM messages")).scalars().all()
            orphans = conn.execute(text("SELECT content FROM orphaned_messages")).scalars().all()
        assert kept == ["kept"]
        assert orphans == ["orphan pg"]
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM conversations WHERE id=:cid"), {"cid": conv_id})
            remaining = conn.execute(text("SELECT COUNT(*) FROM messages")).scalar()
        assert remaining == 0
    finally:
        Base.metadata.drop_all(bind=engine)
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS orphaned_messages"))
        engine.dispose()
