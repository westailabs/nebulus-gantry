"""Migration tests for conversation/message AUTOINCREMENT and cascading FKs."""
import json
import os
import uuid
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from sqlalchemy import create_engine, event, inspect, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.chat_schema import (  # noqa: E402
    migrate_chat_integrity,
    preflight_chat_integrity,
    report_dangling_personas,
    report_orphaned_messages,
)
from backend.database import Base, get_engine  # noqa: E402
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.user import User  # noqa: E402, F401
from backend.services.chat_service import ChatService  # noqa: E402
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
    assert orphans == [{"id": 9, "conversation_id": 99}]
    assert migrate_chat_integrity(engine, dry_run=True)["orphaned_messages"] == orphans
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


def test_sqlite_migration_does_not_reuse_deleted_max_conversation_id(tmp_path):
    engine = _legacy_sqlite(tmp_path / "deleted-max.db")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(
            text(
                "INSERT INTO conversations "
                "(id, user_id, title, pinned, created_at, updated_at) "
                "VALUES (3, 1, 'Deleted max', 0, :now, :now)"
            ),
            {"now": _now()},
        )
        conn.execute(
            text(
                "INSERT INTO messages (id, conversation_id, role, content, created_at) "
                "VALUES (4, 3, 'user', 'orphan of deleted max', :now), "
                "(50, 99, 'user', 'high orphan', :now)"
            ),
            {"now": _now()},
        )
        conn.execute(text("DELETE FROM conversations WHERE id=3"))
        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(timestamp, action, resource_type, resource_id) "
                "VALUES (:now, 'chat.query', 'conversation', 3)"
            ),
            {"now": _now()},
        )
    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        session.add(Conversation(user_id=1, title="after deleted max", pinned=False))
        session.commit()
        new_conv = (
            session.query(Conversation).filter_by(title="after deleted max").one()
        )
        assert new_conv.id > 3
        session.add(
            Message(conversation_id=new_conv.id, role="user", content="next message")
        )
        session.commit()
        new_msg = session.query(Message).filter_by(content="next message").one()
        assert new_msg.id > 50
        orphans = session.execute(
            text("SELECT id, conversation_id FROM orphaned_messages ORDER BY id")
        ).all()
        assert (4, 3) in orphans
        assert (50, 99) in orphans
    finally:
        session.close()
        engine.dispose()


def _legacy_with_highest_thread(path):
    engine = _legacy_sqlite(path)
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("DELETE FROM messages WHERE id=9"))
        conn.execute(
            text(
                "INSERT INTO conversations "
                "(id, user_id, title, pinned, created_at, updated_at) "
                "VALUES (3, 1, 'Highest thread', 0, :now, :now)"
            ),
            {"now": _now()},
        )
        conn.execute(
            text(
                "INSERT INTO messages (id, conversation_id, role, content, created_at) "
                "VALUES (4, 3, 'user', 'highest user', :now), "
                "(5, 3, 'assistant', 'highest assistant', :now)"
            ),
            {"now": _now()},
        )
    return engine


def _develop_orm_cascade_delete(engine, conversation_id):
    """Delete a conversation the way develop's ORM cascade does.

    develop uses cascade=\"all, delete-orphan\" without passive_deletes, so
    SQLAlchemy deletes the child messages and then the conversation.
    """
    session = sessionmaker(bind=engine)()
    try:
        conversation = (
            session.query(Conversation).filter_by(id=conversation_id).one()
        )
        deleted_messages = [message.id for message in conversation.messages]
        for message in list(conversation.messages):
            session.delete(message)
        session.delete(conversation)
        session.commit()
        return deleted_messages
    finally:
        session.close()


def test_sqlite_orm_cascade_delete_without_audit_cannot_recover_ids(tmp_path):
    engine = _legacy_with_highest_thread(tmp_path / "orm-no-audit.db")
    deleted_messages = _develop_orm_cascade_delete(engine, 3)
    assert deleted_messages == [4, 5]
    with engine.connect() as conn:
        remaining_convs = conn.execute(
            text("SELECT MAX(id) FROM conversations")
        ).scalar()
        remaining_msgs = conn.execute(text("SELECT MAX(id) FROM messages")).scalar()
    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        session.add(Conversation(user_id=1, title="after orm delete", pinned=False))
        session.commit()
        new_conv = (
            session.query(Conversation).filter_by(title="after orm delete").one()
        )
        session.add(
            Message(
                conversation_id=new_conv.id,
                role="user",
                content="after orm delete",
            )
        )
        session.commit()
        new_msg = session.query(Message).filter_by(content="after orm delete").one()
        new_conv_id = new_conv.id
        new_msg_id = new_msg.id
    finally:
        session.close()
        engine.dispose()
    # Develop's cascade removes the conversation and its messages. With no
    # audit row, quarantine row, or retained sequence, those IDs cannot be
    # recovered. Rule 2 states that pre-migration limit.
    assert remaining_convs == 2
    assert remaining_msgs == 3
    assert new_conv_id == 3
    assert new_msg_id == 4


def test_sqlite_orm_cascade_delete_with_chat_query_audit_does_not_reuse_ids(
    tmp_path,
):
    engine = _legacy_with_highest_thread(tmp_path / "orm-audit.db")
    deleted_messages = _develop_orm_cascade_delete(engine, 3)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(timestamp, action, resource_type, resource_id, detail) "
                "VALUES (:now, 'chat.query', 'conversation', 3, :detail)"
            ),
            {
                "now": _now(),
                "detail": json.dumps({"message_id": 5}),
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(timestamp, action, resource_type, resource_id, detail) "
                "VALUES (:now, 'chat.query', 'conversation', 3, :detail)"
            ),
            {"now": _now(), "detail": "not-json"},
        )
    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        session.add(Conversation(user_id=1, title="after orm delete", pinned=False))
        session.commit()
        new_conv = (
            session.query(Conversation).filter_by(title="after orm delete").one()
        )
        session.add(
            Message(
                conversation_id=new_conv.id,
                role="user",
                content="after orm delete",
            )
        )
        session.commit()
        new_msg = session.query(Message).filter_by(content="after orm delete").one()
        assert new_conv.id > 3
        assert new_msg.id > max(deleted_messages)
    finally:
        session.close()
        engine.dispose()


def test_sqlite_high_water_only_rises(tmp_path):
    engine = _legacy_sqlite(tmp_path / "high-water.db")
    migrate_chat_integrity(engine)
    with engine.begin() as conn:
        before = conn.execute(
            text(
                "SELECT max_id FROM chat_id_high_water "
                "WHERE name='conversations'"
            )
        ).scalar()
        conn.execute(
            text(
                "UPDATE chat_id_high_water SET max_id=100 "
                "WHERE name='conversations'"
            )
        )
    migrate_chat_integrity(engine)
    with engine.connect() as conn:
        after = conn.execute(
            text(
                "SELECT max_id FROM chat_id_high_water "
                "WHERE name='conversations'"
            )
        ).scalar()
        sequence = conn.execute(
            text("SELECT seq FROM sqlite_sequence WHERE name='conversations'")
        ).scalar()
    session = sessionmaker(bind=engine)()
    try:
        session.add(Conversation(user_id=1, title="after high water", pinned=False))
        session.commit()
        created = (
            session.query(Conversation).filter_by(title="after high water").one()
        )
        created_id = created.id
    finally:
        session.close()
        engine.dispose()
    assert before >= 2
    assert after == 100
    assert sequence >= 100
    assert created_id > 100


def test_orm_inserts_raise_high_water_in_their_transaction(tmp_path):
    engine = _legacy_sqlite(tmp_path / "orm-high-water.db")
    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        conversation = Conversation(id=200, user_id=1, title="ORM", pinned=False)
        session.add(conversation)
        session.flush()
        session.add(Message(id=300, conversation_id=200, role="user", content="ORM"))
        session.flush()
        marks = dict(session.execute(text("SELECT name, max_id FROM chat_id_high_water")).all())
        assert marks["conversations"] == 200
        assert marks["messages"] == 300
        session.rollback()
        marks = dict(session.execute(text("SELECT name, max_id FROM chat_id_high_water")).all())
        assert marks["conversations"] < 200
        assert marks["messages"] < 300
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize("kind", ["conversation", "unowned_message", "orphan_message"])
def test_sqlite_quarantine_collision_rolls_back_without_losing_rows(tmp_path, kind):
    engine = _legacy_sqlite(tmp_path / f"collision-{kind}.db")
    migrate_chat_integrity(engine)
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        if kind in ("conversation", "unowned_message"):
            conn.execute(
                text("INSERT INTO conversations (id, user_id, title, pinned) "
                     "VALUES (200, 9999, 'new conversation', 0)")
            )
            conn.execute(
                text("INSERT INTO messages (id, conversation_id, role, content) "
                     "VALUES (300, 200, 'user', 'new message')")
            )
        else:
            conn.execute(
                text("INSERT INTO messages (id, conversation_id, role, content) "
                     "VALUES (300, 9999, 'user', 'new message')")
            )
        if kind == "conversation":
            conn.execute(
                text("INSERT INTO orphaned_conversations "
                     "(id, user_id, title, pinned, quarantined_at) "
                     "VALUES (200, 123, 'old conversation', 0, :now)"),
                {"now": _now()},
            )
        else:
            conn.execute(
                text("INSERT INTO orphaned_messages "
                     "(id, conversation_id, role, content, quarantined_at) "
                     "VALUES (300, 123, 'user', 'old message', :now)"),
                {"now": _now()},
            )
    with pytest.raises(RuntimeError, match="quarantine ID collision"):
        migrate_chat_integrity(engine)
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT content FROM messages WHERE id=300")
        ).scalar() == "new message"
        if kind == "conversation":
            assert conn.execute(
                text("SELECT title FROM orphaned_conversations WHERE id=200")
            ).scalar() == "old conversation"
        else:
            assert conn.execute(
                text("SELECT content FROM orphaned_messages WHERE id=300")
            ).scalar() == "old message"
    engine.dispose()


def test_sqlite_migration_preserves_views_and_view_triggers(tmp_path):
    engine = _legacy_sqlite(tmp_path / "views.db")
    with engine.begin() as conn:
        conn.execute(text("CREATE VIEW chat_view AS SELECT id, title FROM conversations"))
        conn.execute(text("CREATE VIEW nested_chat_view AS SELECT * FROM chat_view"))
        conn.execute(
            text(
                "CREATE TRIGGER chat_view_update INSTEAD OF UPDATE ON chat_view "
                "BEGIN UPDATE conversations SET title=NEW.title WHERE id=OLD.id; END"
            )
        )
    for _ in range(2):
        migrate_chat_integrity(engine)
        with engine.begin() as conn:
            conn.execute(text("UPDATE chat_view SET title='view updated' WHERE id=1"))
            assert conn.execute(
                text("SELECT title FROM nested_chat_view WHERE id=1")
            ).scalar() == "view updated"
            assert not conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='view' "
                     "AND instr(lower(sql), '_old_chat_integrity') > 0")
            ).all()
    engine.dispose()


def test_sqlite_migration_rejects_view_pointing_at_old_chat_table(tmp_path):
    engine = _legacy_sqlite(tmp_path / "old-view.db")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE VIEW old_chat_view AS "
                "SELECT * FROM conversations_old_chat_integrity"
            )
        )
    with pytest.raises(RuntimeError, match="views reference old chat tables"):
        migrate_chat_integrity(engine)
    with engine.connect() as conn:
        assert "AUTOINCREMENT" not in conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar().upper()
    engine.dispose()


def test_sqlite_migration_seeds_message_sequence_from_chat_query_audit(tmp_path):
    engine = _legacy_sqlite(tmp_path / "audit-message-sequence.db")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(timestamp, action, resource_type, resource_id, detail) "
                "VALUES (:now, 'chat.query', 'conversation', 1, :detail), "
                "(:now, 'chat.query', 'conversation', 1, '{malformed'), "
                "(:now, 'chat.query', 'conversation', 1, '[]')"
            ),
            {
                "now": _now(),
                "detail": json.dumps({"message_id": 700}),
            },
        )
    migrate_chat_integrity(engine)
    session = sessionmaker(bind=engine)()
    try:
        message = Message(
            conversation_id=1, role="user", content="after audit high-water"
        )
        session.add(message)
        session.commit()
        assert message.id > 700
    finally:
        session.close()
        engine.dispose()


def test_sqlite_migration_quarantines_conversations_with_missing_users(
    tmp_path, caplog
):
    engine = _legacy_sqlite(tmp_path / "missing-user.db")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(
            text(
                "INSERT INTO conversations "
                "(id, user_id, title, pinned, created_at, updated_at) "
                "VALUES (8, 9999, 'deleted user thread', 0, :now, :now)"
            ),
            {"now": _now()},
        )
        conn.execute(
            text(
                "INSERT INTO messages "
                "(id, conversation_id, role, content, created_at) "
                "VALUES (70, 8, 'user', 'private orphan', :now)"
            ),
            {"now": _now()},
        )

    report = migrate_chat_integrity(engine, dry_run=True)
    assert report["orphaned_user_conversations"] == [
        {"id": 8, "user_id": 9999}
    ]
    assert report["orphaned_user_messages"] == [
        {"id": 70, "conversation_id": 8}
    ]
    with caplog.at_level("WARNING", logger="backend.chat_schema"):
        migrate_chat_integrity(engine)
    with engine.connect() as conn:
        conversations = conn.execute(
            text("SELECT id FROM orphaned_conversations")
        ).scalars().all()
        messages = conn.execute(
            text("SELECT id, conversation_id, content FROM orphaned_messages")
        ).all()
        remaining = conn.execute(
            text("SELECT COUNT(*) FROM conversations WHERE user_id=9999")
        ).scalar()
        problems = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
    engine.dispose()
    assert conversations == [8]
    assert set(messages) == {
        (9, 99, "orphaned leftover"),
        (70, 8, "private orphan"),
    }
    assert remaining == 0
    assert problems == []
    assert any(
        "1 conversation(s) and 1 message(s)" in record.getMessage()
        for record in caplog.records
    )


def test_sqlite_migration_clears_dangling_persona_and_survives_restart(
    tmp_path, caplog
):
    engine = _legacy_sqlite(tmp_path / "dangling-persona.db")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("UPDATE conversations SET persona_id=9999 WHERE id=1"))
    dangling = report_dangling_personas(engine)
    assert len(dangling) == 1
    assert dangling[0]["id"] == 1
    assert dangling[0]["persona_id"] == 9999
    migrate_chat_integrity(engine)
    with engine.connect() as conn:
        persona_id = conn.execute(
            text("SELECT persona_id FROM conversations WHERE id=1")
        ).scalar()
        problems = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
        conv_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
    assert persona_id is None
    assert problems == []
    assert "AUTOINCREMENT" in conv_sql.upper()
    migrate_chat_integrity(engine)
    with engine.connect() as conn:
        still = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
        persona_again = conn.execute(
            text("SELECT persona_id FROM conversations WHERE id=1")
        ).scalar()
    engine.dispose()
    assert still == []
    assert persona_again is None
    assert any(
        "conversation_id=1 persona_id=9999" in record.getMessage()
        for record in caplog.records
    )


def test_sqlite_dry_run_reports_without_changing_schema(tmp_path):
    engine = _legacy_sqlite(tmp_path / "dry-run.db")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("UPDATE conversations SET persona_id=9999 WHERE id=1"))
        before_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
        before_messages = conn.execute(text("SELECT COUNT(*) FROM messages")).scalar()
    report = migrate_chat_integrity(engine, dry_run=True)
    preflight = preflight_chat_integrity(engine)
    with engine.connect() as conn:
        after_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
        after_messages = conn.execute(text("SELECT COUNT(*) FROM messages")).scalar()
        tables = {
            row[0]
            for row in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            )
        }
        persona_id = conn.execute(
            text("SELECT persona_id FROM conversations WHERE id=1")
        ).scalar()
    engine.dispose()
    assert report is not None
    assert len(report["orphaned_messages"]) == 1
    assert report["dangling_personas"][0]["persona_id"] == 9999
    assert preflight["already_migrated"] is False
    assert after_sql == before_sql
    assert after_messages == before_messages
    assert "orphaned_messages" not in tables
    assert persona_id == 9999
    assert "AUTOINCREMENT" not in after_sql.upper()


def test_sqlite_migration_replays_custom_index_and_trigger(tmp_path):
    engine = _legacy_sqlite(tmp_path / "custom-objects.db")
    with engine.begin() as conn:
        conn.execute(
            text("CREATE INDEX ix_conversations_title ON conversations (title)")
        )
        conn.execute(
            text(
                "CREATE TRIGGER conversations_touch AFTER UPDATE ON conversations "
                "BEGIN SELECT 1; END"
            )
        )
    migrate_chat_integrity(engine)
    with engine.connect() as conn:
        names = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type IN ('index', 'trigger')"
                )
            )
        }
    engine.dispose()
    assert "ix_conversations_title" in names
    assert "conversations_touch" in names


def test_sqlite_migration_restores_foreign_keys_after_failure(tmp_path, monkeypatch):
    engine = _legacy_sqlite(tmp_path / "fk-restore.db")

    def boom(_cursor):
        raise RuntimeError("injected migration failure")

    monkeypatch.setattr("backend.chat_schema._sqlite_rebuild", boom)
    with pytest.raises(RuntimeError, match="injected migration failure"):
        migrate_chat_integrity(engine)
    with engine.connect() as conn:
        enabled = conn.execute(text("PRAGMA foreign_keys")).scalar()
        conv_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
    engine.dispose()
    assert enabled == 1
    assert "AUTOINCREMENT" not in conv_sql.upper()


def test_sqlite_migration_logs_start_finish_and_quarantine(tmp_path, caplog):
    engine = _legacy_sqlite(tmp_path / "logs.db")
    with caplog.at_level("INFO", logger="backend.chat_schema"):
        migrate_chat_integrity(engine)
    engine.dispose()
    messages = [record.getMessage() for record in caplog.records]
    assert any("migration starting" in msg for msg in messages)
    assert any("migration finished" in msg for msg in messages)
    assert any("quarantined 1 orphaned message" in msg for msg in messages)


@pytest.mark.skipif(not _postgres_url(), reason="GANTRY_TEST_POSTGRES_URL is not set")
def test_postgresql_add_message_locks_before_insert_in_same_transaction():
    engine = create_engine(_postgres_url())
    session = sessionmaker(bind=engine)()
    user = User(
        email=f"chat-lock-{uuid.uuid4()}@example.com",
        password_hash="x",
        display_name="Lock Test",
        role="user",
    )
    try:
        Base.metadata.create_all(bind=engine)
        session.add(user)
        session.commit()
        conversation = Conversation(
            user_id=user.id, title="lock test", pinned=False
        )
        session.add(conversation)
        session.commit()
        statements = []

        def record_sql(conn, _cursor, statement, _params, _context, _many):
            upper = statement.upper()
            if "FOR UPDATE" in upper or "INSERT INTO MESSAGES" in upper:
                statements.append((upper, conn.get_transaction()))

        event.listen(engine, "before_cursor_execute", record_sql)
        try:
            ChatService(session).add_message(
                conversation.id,
                "user",
                "locked write",
                user_id=user.id,
                created_at=conversation.created_at,
            )
        finally:
            event.remove(engine, "before_cursor_execute", record_sql)

        lock_indexes = [
            index for index, (sql, _) in enumerate(statements) if "FOR UPDATE" in sql
        ]
        write_indexes = [
            index
            for index, (sql, _) in enumerate(statements)
            if "INSERT INTO MESSAGES" in sql
        ]
        assert lock_indexes and write_indexes
        lock_index, write_index = lock_indexes[0], write_indexes[0]
        assert lock_index < write_index
        assert statements[lock_index][1] is statements[write_index][1]
    finally:
        if session.in_transaction():
            session.rollback()
        if user.id is not None:
            conversation_row = (
                session.query(Conversation).filter_by(user_id=user.id).first()
            )
            if conversation_row is not None:
                session.delete(conversation_row)
            session.delete(user)
            session.commit()
        session.close()
        engine.dispose()


def test_sqlite_fk_check_rolls_back_unrepairable_violation(tmp_path):
    engine = _legacy_sqlite(tmp_path / "bad-session.db")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(
            text(
                "INSERT INTO sessions (user_id, token, expires_at, created_at) "
                "VALUES (9999, 'dangling-session', :now, :now)"
            ),
            {"now": _now()},
        )
        before_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
    with pytest.raises(RuntimeError, match="foreign key check failed"):
        migrate_chat_integrity(engine)
    with engine.connect() as conn:
        after_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='conversations'")
        ).scalar()
        enabled = conn.execute(text("PRAGMA foreign_keys")).scalar()
        session_user = conn.execute(
            text("SELECT user_id FROM sessions WHERE token='dangling-session'")
        ).scalar()
        live = conn.execute(
            text("SELECT COUNT(*) FROM conversations")
        ).scalar()
    engine.dispose()
    assert after_sql == before_sql
    assert "AUTOINCREMENT" not in after_sql.upper()
    assert enabled == 1
    assert session_user == 9999
    assert live == 2
