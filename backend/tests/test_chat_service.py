"""Tests for ChatService: CRUD conversations/messages, auto-title, user isolation."""
import os

# Set test database URL before any backend imports to avoid the module-level
# create_all in dependencies.py trying to open the default sqlite file.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.models.session import Session  # noqa: E402, F401
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.persona import Persona  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.chat_service import ChatService, ConversationUnavailable  # noqa: E402
from backend.services.persona_service import PersonaService  # noqa: E402


# -- Test database setup ------------------------------------------------------


@pytest.fixture(autouse=True)
def setup_db():
    """Create an isolated in-memory database for each test."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    yield TestSessionLocal
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db(setup_db):
    """Provide a test database session."""
    session = setup_db()
    try:
        yield session
    finally:
        session.close()


def _reuse_conversation(db, conversation_id: int, user_id: int) -> Conversation:
    from datetime import datetime, timezone

    reused = Conversation(
        id=conversation_id,
        user_id=user_id,
        title="Reused",
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(reused)
    db.commit()
    db.refresh(reused)
    return reused


def _run_raced_saves(session_factory, owner_id, conv_id, created_at, snapshot):
    import threading

    barrier = threading.Barrier(3)
    results = {}

    def run(name, fn):
        session = session_factory()
        try:
            barrier.wait(timeout=5)
            results[name] = fn(session)
        except Exception as exc:  # noqa: BLE001 - the assertion reports the race error
            results[name] = exc
        finally:
            session.close()

    def do_delete(session):
        return ChatService(session).delete_conversation_if_empty(
            conv_id, owner_id, **snapshot
        )

    def do_insert(session, role, content):
        try:
            ChatService(session).add_message(
                conv_id, role, content, user_id=owner_id, created_at=created_at
            )
        except ConversationUnavailable:
            return "refused"
        return "saved"

    threads = [
        threading.Thread(target=run, args=("deleted", do_delete)),
        threading.Thread(
            target=run,
            args=("user", lambda session: do_insert(session, "user", "raced user")),
        ),
        threading.Thread(
            target=run,
            args=("assistant", lambda session: do_insert(session, "assistant", "late assistant")),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert not any(isinstance(value, Exception) for value in results.values()), results
    return results


def _assert_race_left_no_orphans(session, results, owner_id, other_id, conv_id, created_at):
    messages = session.query(Message).all()
    for message in messages:
        stored = session.query(Conversation).filter(
            Conversation.id == message.conversation_id
        ).one()
        assert stored.user_id == owner_id
        assert stored.created_at == created_at
    if results["deleted"] is True:
        assert messages == []
    chat = ChatService(session)
    if chat.get_conversation(conv_id, owner_id) is not None:
        assert chat.delete_conversation(conv_id, owner_id)
    _reuse_conversation(session, conv_id, other_id)
    _reject_late_reply(chat, conv_id, owner_id, created_at, "late assistant after reuse")
    assert chat.get_messages(conv_id) == []
    leaked = session.query(Message).filter(
        Message.content == "late assistant after reuse"
    ).count()
    assert leaked == 0


def _race_delete_against_inserts(db_path, owner_id, other_id, conv_id, created_at, snapshot):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"timeout": 15, "check_same_thread": False},
    )
    RaceSession = sessionmaker(bind=engine)
    results = _run_raced_saves(RaceSession, owner_id, conv_id, created_at, snapshot)
    check = RaceSession()
    try:
        _assert_race_left_no_orphans(
            check, results, owner_id, other_id, conv_id, created_at
        )
    finally:
        check.close()
        engine.dispose()


def _reject_late_reply(chat, conversation_id: int, user_id: int, created_at, content: str) -> None:
    with pytest.raises(ConversationUnavailable):
        chat.add_message(
            conversation_id,
            "assistant",
            content,
            user_id=user_id,
            created_at=created_at,
        )


def _save(chat, conv, role: str, content: str):
    return chat.add_message(
        conv.id,
        role,
        content,
        user_id=conv.user_id,
        created_at=conv.created_at,
    )


def _make_user(db, email: str = "alice@example.com") -> User:
    """Helper to create a test user via AuthService."""
    auth = AuthService(db)
    return auth.create_user(
        email=email,
        password="testpass",
        display_name=email.split("@")[0].capitalize(),
    )


# -- TestCreateConversation ---------------------------------------------------


class TestCreateConversation:
    """Test ChatService.create_conversation."""

    def test_creates_with_default_title(self, db):
        """Default title is 'New Thread', correct user_id, non-null id."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        assert conv.id is not None
        assert conv.user_id == user.id
        assert conv.title == "New Thread"

    def test_creates_with_custom_title(self, db):
        """Custom title parameter is stored correctly."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id, title="My Custom Chat")

        assert conv.title == "My Custom Chat"

    def test_assigns_default_system_persona(self, db):
        """New conversations get the system default persona when one exists."""
        user = _make_user(db)
        default = PersonaService(db).create_persona(
            None, "CPA Assistant", "CPA prompt", is_default=True
        )
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        assert conv.persona_id == default.id
        assert conv.persona_name == "CPA Assistant"

    def test_leaves_persona_unset_when_no_default(self, db):
        """Without a system default, new conversations have no persona."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        assert conv.persona_id is None
        assert conv.persona_name is None


# -- TestGetConversations -----------------------------------------------------


class TestGetConversations:
    """Test ChatService.get_conversations."""

    def test_returns_user_conversations_ordered(self, db):
        """Returns conversations ordered by updated_at descending."""
        user = _make_user(db)
        chat = ChatService(db)

        conv1 = chat.create_conversation(user.id, title="First")
        conv2 = chat.create_conversation(user.id, title="Second")
        # Touch conv1 by adding a message so its updated_at is newer
        _save(chat, conv1, "user", "hello")

        result = chat.get_conversations(user.id)

        assert len(result) == 2
        # conv1 was updated most recently, so it should come first
        assert result[0].id == conv1.id
        assert result[1].id == conv2.id

    def test_returns_empty_for_no_conversations(self, db):
        """Returns empty list when user has no conversations."""
        user = _make_user(db)
        chat = ChatService(db)

        result = chat.get_conversations(user.id)
        assert result == []

    def test_does_not_return_other_users_conversations(self, db):
        """User can only see their own conversations."""
        user_a = _make_user(db, email="a@example.com")
        user_b = _make_user(db, email="b@example.com")
        chat = ChatService(db)

        chat.create_conversation(user_a.id, title="A's chat")
        chat.create_conversation(user_b.id, title="B's chat")

        result_a = chat.get_conversations(user_a.id)
        result_b = chat.get_conversations(user_b.id)

        assert len(result_a) == 1
        assert result_a[0].title == "A's chat"
        assert len(result_b) == 1
        assert result_b[0].title == "B's chat"


# -- TestGetConversation ------------------------------------------------------


class TestGetConversation:
    """Test ChatService.get_conversation."""

    def test_returns_conversation(self, db):
        """Returns conversation by id and user_id."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id, title="Test")

        result = chat.get_conversation(conv.id, user.id)
        assert result is not None
        assert result.id == conv.id
        assert result.title == "Test"

    def test_returns_none_for_wrong_user(self, db):
        """Returns None when a different user tries to access the conversation."""
        user_a = _make_user(db, email="a@example.com")
        user_b = _make_user(db, email="b@example.com")
        chat = ChatService(db)

        conv = chat.create_conversation(user_a.id)

        result = chat.get_conversation(conv.id, user_b.id)
        assert result is None

    def test_returns_none_for_nonexistent(self, db):
        """Returns None for an invalid conversation id."""
        user = _make_user(db)
        chat = ChatService(db)

        result = chat.get_conversation(99999, user.id)
        assert result is None


# -- TestDeleteConversation ---------------------------------------------------


class TestDeleteConversation:
    """Test ChatService.delete_conversation."""

    def test_deletes_conversation(self, db):
        """Deletes conversation and confirms it's gone."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        conv_id = conv.id

        result = chat.delete_conversation(conv_id, user.id)
        assert result is True
        assert chat.get_conversation(conv_id, user.id) is None

    def test_returns_false_for_wrong_user(self, db):
        """Cannot delete another user's conversation."""
        user_a = _make_user(db, email="a@example.com")
        user_b = _make_user(db, email="b@example.com")
        chat = ChatService(db)

        conv = chat.create_conversation(user_a.id)

        result = chat.delete_conversation(conv.id, user_b.id)
        assert result is False
        # Confirm conversation still exists for original owner
        assert chat.get_conversation(conv.id, user_a.id) is not None

    def test_returns_false_for_nonexistent(self, db):
        """Returns False for an invalid conversation id."""
        user = _make_user(db)
        chat = ChatService(db)

        result = chat.delete_conversation(99999, user.id)
        assert result is False


# -- TestAddMessage -----------------------------------------------------------


class TestDeleteConversationIfEmpty:
    """Empty-thread cleanup is one owner-filtered delete."""

    def _snapshot(self, conv):
        return {
            "title": conv.title,
            "pinned": bool(conv.pinned),
            "persona_id": conv.persona_id,
            "document_scope": conv.document_scope,
            "updated_at": conv.updated_at,
        }

    def test_deletes_empty_untouched_conversation_for_owner(self, db):
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        conv_id = conv.id
        assert chat.delete_conversation_if_empty(conv_id, user.id, **self._snapshot(conv))
        assert chat.get_conversation(conv_id, user.id) is None

    def test_does_not_delete_when_messages_exist(self, db):
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        snapshot = self._snapshot(conv)
        _save(chat, conv, "user", "already here")
        assert not chat.delete_conversation_if_empty(conv.id, user.id, **snapshot)
        assert chat.get_conversation(conv.id, user.id) is not None

    def test_does_not_delete_another_users_conversation(self, db):
        owner = _make_user(db, email="owner@example.com")
        other = _make_user(db, email="other@example.com")
        chat = ChatService(db)
        conv = chat.create_conversation(owner.id)
        assert not chat.delete_conversation_if_empty(
            conv.id, other.id, **self._snapshot(conv)
        )
        assert chat.get_conversation(conv.id, owner.id) is not None

    def test_does_not_delete_when_title_pin_persona_scope_or_updated_at_changed(self, db):
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        snapshot = self._snapshot(conv)

        conv.title = "Renamed"
        db.commit()
        assert not chat.delete_conversation_if_empty(conv.id, user.id, **snapshot)
        conv.title = snapshot["title"]

        conv.pinned = True
        db.commit()
        assert not chat.delete_conversation_if_empty(conv.id, user.id, **snapshot)
        conv.pinned = False

        conv.document_scope = '[{"type":"document","id":1}]'
        db.commit()
        assert not chat.delete_conversation_if_empty(conv.id, user.id, **snapshot)
        conv.document_scope = None

        persona = PersonaService(db).create_persona(user.id, "Local", "Prompt")
        conv.persona_id = persona.id
        db.commit()
        assert not chat.delete_conversation_if_empty(conv.id, user.id, **snapshot)
        conv.persona_id = snapshot["persona_id"]

        from datetime import datetime, timedelta, timezone

        conv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=5)
        db.commit()
        assert not chat.delete_conversation_if_empty(conv.id, user.id, **snapshot)
        assert chat.get_conversation(conv.id, user.id) is not None

    def test_late_reply_does_not_attach_to_a_reused_conversation(self, db):
        owner = _make_user(db)
        other = _make_user(db, email="other@example.com")
        chat = ChatService(db)
        conv = chat.create_conversation(owner.id)
        conv_id = conv.id
        created_at = conv.created_at
        assert chat.delete_conversation_if_empty(conv_id, owner.id, **self._snapshot(conv))

        reused = chat.create_conversation(other.id)
        if reused.id != conv_id:
            db.delete(reused)
            db.commit()
            reused = _reuse_conversation(db, conv_id, other.id)

        with pytest.raises(ConversationUnavailable):
            chat.add_message(
                conv_id, "user", "orphan user", user_id=owner.id, created_at=created_at
            )
        _reject_late_reply(chat, conv_id, owner.id, created_at, "late assistant")
        assert chat.get_messages(reused.id) == []
        assert db.query(Message).filter(Message.content == "late assistant").count() == 0
        assert chat.get_conversation(reused.id, other.id) is not None

    def test_races_delete_if_empty_against_message_insert(self, tmp_path):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from backend.models.user_preference import UserPreference  # noqa: F401

        engine = create_engine(
            f"sqlite:///{tmp_path / 'race.db'}",
            connect_args={"timeout": 15, "check_same_thread": False},
        )
        Base.metadata.create_all(bind=engine)
        setup = sessionmaker(bind=engine)()
        try:
            owner = _make_user(setup, email="owner-race@example.com")
            other = _make_user(setup, email="other-race@example.com")
            conv = ChatService(setup).create_conversation(owner.id)
            conv_id, created_at = conv.id, conv.created_at
            snapshot = self._snapshot(conv)
            owner_id, other_id = owner.id, other.id
        finally:
            setup.close()
            engine.dispose()
        _race_delete_against_inserts(
            tmp_path / "race.db", owner_id, other_id, conv_id, created_at, snapshot
        )


class _ForeignKeyError(Exception):
    pgcode = "23503"

    def __str__(self):
        return "insert or update violates foreign key constraint"


class _UniqueError(Exception):
    pgcode = "23505"

    def __str__(self):
        return "duplicate key value violates unique constraint"


class TestAddMessage:
    """Test ChatService.add_message."""

    def test_integrity_error_is_unavailable_not_a_stored_row(self, db, monkeypatch):
        """A foreign-key race must not 500 or leave an orphaned message."""
        from sqlalchemy.exc import IntegrityError

        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        def boom(*args, **kwargs):
            raise IntegrityError("INSERT", {}, _ForeignKeyError())

        monkeypatch.setattr(chat.db, "execute", boom)
        with pytest.raises(ConversationUnavailable):
            _save(chat, conv, "user", "should not stick")
        monkeypatch.undo()
        assert db.query(Message).filter(Message.content == "should not stick").count() == 0

    def test_non_foreign_key_integrity_error_is_reraised(self, db, monkeypatch):
        """A unique or check failure must not look like a missing conversation."""
        from sqlalchemy.exc import IntegrityError

        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        def boom(*args, **kwargs):
            raise IntegrityError("INSERT", {}, _UniqueError())

        monkeypatch.setattr(chat.db, "execute", boom)
        with pytest.raises(IntegrityError):
            _save(chat, conv, "user", "should not stick")

    def test_postgresql_insert_returns_id_from_returning(self):
        """INSERT ... SELECT on PostgreSQL must read RETURNING, not lastrowid."""
        from datetime import datetime, timezone

        from sqlalchemy.dialects import postgresql

        executed = []

        class _Bind:
            class dialect:
                name = "postgresql"

        class _Result:
            def first(self):
                return (91,)

        class _DB:
            def get_bind(self):
                return _Bind()

            def execute(self, statement):
                executed.append(statement)
                compiled = str(statement.compile(dialect=postgresql.dialect()))
                assert "RETURNING" in compiled.upper()
                return _Result()

            def rollback(self):
                raise AssertionError("a returned id must not roll back")

        created_at = datetime.now(timezone.utc).replace(tzinfo=None)
        new_id = ChatService(_DB())._insert_message_row(
            1, "user", "hello", 2, created_at, created_at
        )
        assert new_id == 91
        assert executed

    def test_owned_conversation_exists_does_not_load_history(self, db, monkeypatch):
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        _save(chat, conv, "user", "kept")

        def fail_reload(*args, **kwargs):
            raise AssertionError("existence check must not reload history")

        monkeypatch.setattr(chat, "get_send_view", fail_reload)
        assert chat.owned_conversation_exists(conv.id, user.id, conv.created_at) is True
        assert chat.owned_conversation_exists(conv.id, user.id + 1, conv.created_at) is False

    def test_adds_message(self, db):
        """Creates message with correct content, role, and conversation_id."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        msg = _save(chat, conv, "user", "Hello, world!")

        assert msg.id is not None
        assert msg.conversation_id == conv.id
        assert msg.role == "user"
        assert msg.content == "Hello, world!"

    def test_auto_titles_on_first_user_message(self, db):
        """First user message replaces 'New Thread' title."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        assert conv.title == "New Thread"
        _save(chat, conv, "user", "Tell me about Python")
        db.refresh(conv)

        assert conv.title == "Tell me about Python"

    def test_auto_title_truncates_long_message(self, db):
        """Truncates title at 60 chars with '...' on word boundary."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        # A message longer than 60 characters
        long_msg = "This is a very long message that should be truncated at word boundary for the title"
        _save(chat, conv, "user", long_msg)
        db.refresh(conv)

        assert len(conv.title) <= 63  # 60 chars max + "..."
        assert conv.title.endswith("...")
        assert conv.title != long_msg

    def test_does_not_retitle_on_second_message(self, db):
        """Title stays from first message; second message does not change it."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        _save(chat, conv, "user", "First question")
        db.refresh(conv)
        first_title = conv.title

        _save(chat, conv, "user", "Second question")
        db.refresh(conv)

        assert conv.title == first_title
        assert conv.title == "First question"

    def test_does_not_insert_for_another_user_or_missing_conversation(self, db):
        owner = _make_user(db)
        other = _make_user(db, email="other@example.com")
        chat = ChatService(db)
        conv = chat.create_conversation(owner.id)
        with pytest.raises(ConversationUnavailable):
            chat.add_message(
                conv.id, "user", "nope", user_id=other.id, created_at=conv.created_at
            )
        with pytest.raises(ConversationUnavailable):
            chat.add_message(
                99999, "assistant", "missing", user_id=owner.id, created_at=conv.created_at
            )
        assert chat.get_messages(conv.id) == []
        assert db.query(Message).count() == 0

    def test_sources_update_only_touches_the_written_row(self, db):
        owner = _make_user(db)
        other = _make_user(db, email="other@example.com")
        chat = ChatService(db)
        conv = chat.create_conversation(owner.id)
        message = _save(chat, conv, "assistant", "answer")
        assert chat.set_message_sources(
            message.id, conv.id, owner.id, conv.created_at, "[1]"
        )
        db.refresh(message)
        assert message.sources == "[1]"
        assert not chat.set_message_sources(
            message.id + 1, conv.id, owner.id, conv.created_at, "[2]"
        )
        other_conv = chat.create_conversation(other.id)
        other_msg = _save(chat, other_conv, "assistant", "theirs")
        assert not chat.set_message_sources(
            other_msg.id, conv.id, owner.id, conv.created_at, "[3]"
        )
        db.refresh(other_msg)
        assert other_msg.sources is None

    def test_does_not_title_on_assistant_message(self, db):
        """Assistant messages don't trigger auto-title."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        _save(chat, conv, "assistant", "I can help with that")
        db.refresh(conv)

        assert conv.title == "New Thread"


# -- TestGetMessages ----------------------------------------------------------


class TestGetMessages:
    """Test ChatService.get_messages."""

    def test_returns_messages_in_order(self, db):
        """Messages are returned ordered by created_at ascending."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        msg1 = _save(chat, conv, "user", "First")
        msg2 = _save(chat, conv, "assistant", "Second")
        msg3 = _save(chat, conv, "user", "Third")

        messages = chat.get_messages(conv.id)

        assert len(messages) == 3
        assert messages[0].id == msg1.id
        assert messages[1].id == msg2.id
        assert messages[2].id == msg3.id
        assert messages[0].content == "First"
        assert messages[1].content == "Second"
        assert messages[2].content == "Third"

    def test_returns_empty_for_no_messages(self, db):
        """Returns empty list for a conversation with no messages."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        messages = chat.get_messages(conv.id)
        assert messages == []


# -- TestUpdateTitle ----------------------------------------------------------


class TestUpdateTitle:
    """Test ChatService.update_title."""

    def test_updates_title(self, db):
        """Changes the conversation title directly."""
        user = _make_user(db)
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)

        chat.update_title(conv.id, "Renamed Chat")
        db.refresh(conv)

        assert conv.title == "Renamed Chat"

    def test_ignores_nonexistent_conversation(self, db):
        """Does not raise an error for an invalid conversation id."""
        chat = ChatService(db)
        # Should not raise
        chat.update_title(99999, "Ghost Title")
