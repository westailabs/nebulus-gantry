"""Owner and created_at scoping for export, search, pin, scope, persona, refresh."""
import os
from datetime import datetime, timezone
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.conversation import Conversation  # noqa: E402
from backend.models.message import Message  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.chat_service import ChatService, ConversationUnavailable  # noqa: E402
from backend.services.export_service import ExportService  # noqa: E402
from backend.services.persona_service import PersonaService  # noqa: E402
import backend.models  # noqa: E402, F401


@pytest.fixture(autouse=True)
def setup_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestSessionLocal
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db(setup_db):
    session = setup_db()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    return TestClient(app)


def _user(db, email):
    auth = AuthService(db)
    user = auth.create_user(
        email=email,
        password="correctpass",
        display_name=email.split("@")[0],
        role="user",
    )
    return user, auth.create_session(user.id)


def _reuse(db, conversation_id, user_id, title="Reused"):
    reused = Conversation(
        id=conversation_id,
        user_id=user_id,
        title=title,
        pinned=False,
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(reused)
    db.commit()
    db.refresh(reused)
    return reused


def test_export_does_not_return_messages_after_id_reuse(db):
    owner, _ = _user(db, "owner-export@example.com")
    other, _ = _user(db, "other-export@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    chat.add_message(
        conv.id, "user", "owner secret", user_id=owner.id, created_at=conv.created_at
    )
    conv_id = conv.id
    created_at = conv.created_at
    assert chat.delete_conversation(conv_id, owner.id)
    reused = _reuse(db, conv_id, other.id, title="Other thread")
    chat.add_message(
        reused.id,
        "user",
        "other secret",
        user_id=other.id,
        created_at=reused.created_at,
    )

    exported = ExportService(db).export_json(conv_id, owner.id)
    assert exported is None
    other_export = ExportService(db).export_json(conv_id, other.id)
    assert other_export is not None
    contents = [msg["content"] for msg in other_export["messages"]]
    assert contents == ["other secret"]
    assert "owner secret" not in contents
    assert created_at != reused.created_at


def test_export_message_read_is_scoped_if_id_is_reused_mid_export(db, monkeypatch):
    owner, _ = _user(db, "race-export@example.com")
    other, _ = _user(db, "race-other@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    chat.add_message(
        conv.id, "user", "owner secret", user_id=owner.id, created_at=conv.created_at
    )
    conv_id = conv.id
    original_created = conv.created_at

    real_owned = ChatService.get_owned_messages

    def swap_then_read(self, conversation_id, user_id, created_at):
        if conversation_id == conv_id and user_id == owner.id:
            chat.delete_conversation(conv_id, owner.id)
            reused = _reuse(db, conv_id, other.id)
            chat.add_message(
                reused.id,
                "user",
                "stolen",
                user_id=other.id,
                created_at=reused.created_at,
            )
        return real_owned(self, conversation_id, user_id, created_at)

    monkeypatch.setattr(ChatService, "get_owned_messages", swap_then_read)
    exported = ExportService(db).export_json(conv_id, owner.id)
    assert exported is None
    leaked = db.query(Message).filter(Message.content == "stolen").count()
    assert leaked == 1
    assert original_created is not None


def test_search_is_scoped_to_caller_and_survives_delete(client, db):
    owner, token = _user(db, "search-owner@example.com")
    other, other_token = _user(db, "search-other@example.com")
    chat = ChatService(db)
    owned = chat.create_conversation(owner.id, title="Owner topic")
    chat.add_message(
        owned.id, "user", "unique-owner-hit", user_id=owner.id, created_at=owned.created_at
    )
    foreign = chat.create_conversation(other.id, title="Other topic")
    chat.add_message(
        foreign.id,
        "user",
        "unique-owner-hit",
        user_id=other.id,
        created_at=foreign.created_at,
    )

    response = client.get("/api/chat/search?q=unique-owner-hit", cookies={"session_token": token})
    assert response.status_code == 200
    results = response.json()["results"]
    assert results
    assert all(item["conversation_id"] == owned.id for item in results)

    other_response = client.get(
        "/api/chat/search?q=unique-owner-hit",
        cookies={"session_token": other_token},
    )
    assert all(item["conversation_id"] == foreign.id for item in other_response.json()["results"])

    assert chat.delete_conversation(owned.id, owner.id)
    after = client.get("/api/chat/search?q=unique-owner-hit", cookies={"session_token": token})
    assert after.status_code == 200
    assert after.json()["results"] == []


def test_pin_update_does_not_touch_a_reused_row(db):
    owner, _ = _user(db, "pin-owner@example.com")
    other, _ = _user(db, "pin-other@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    original_get = ChatService.get_conversation

    def steal(self, conversation_id, user_id):
        found = original_get(self, conversation_id, user_id)
        if found is not None and conversation_id == conv_id and user_id == owner.id:
            db.query(Message).filter(Message.conversation_id == conv_id).delete()
            db.query(Conversation).filter(Conversation.id == conv_id).delete()
            db.commit()
            _reuse(db, conv_id, other.id, title="Other pin")
        return found

    with patch.object(ChatService, "get_conversation", steal):
        result = chat.toggle_pin(conv_id, owner.id)
    assert result is None
    stolen = db.query(Conversation).filter_by(id=conv_id).one()
    assert stolen.user_id == other.id
    assert stolen.pinned is False


def test_document_scope_update_does_not_touch_a_reused_row(db):
    owner, _ = _user(db, "scope-owner@example.com")
    other, _ = _user(db, "scope-other@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    original_get = ChatService.get_conversation

    def steal(self, conversation_id, user_id):
        found = original_get(self, conversation_id, user_id)
        if found is not None and conversation_id == conv_id and user_id == owner.id:
            db.query(Message).filter(Message.conversation_id == conv_id).delete()
            db.query(Conversation).filter(Conversation.id == conv_id).delete()
            db.commit()
            _reuse(db, conv_id, other.id, title="Other scope")
        return found

    with patch.object(ChatService, "get_conversation", steal):
        result = chat.set_document_scope(conv_id, owner.id, '[{"type":"document","id":1}]')
    assert result is None
    stolen = db.query(Conversation).filter_by(id=conv_id).one()
    assert stolen.user_id == other.id
    assert stolen.document_scope is None


def test_persona_update_does_not_touch_a_reused_row(db):
    owner, _ = _user(db, "persona-owner@example.com")
    other, _ = _user(db, "persona-other@example.com")
    chat = ChatService(db)
    personas = PersonaService(db)
    persona = personas.create_persona(owner.id, "Mine", "Prompt")
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    original_first = None

    class _Query:
        def __init__(self, query):
            self._query = query

        def filter(self, *args, **kwargs):
            self._query = self._query.filter(*args, **kwargs)
            return self

        def first(self):
            found = self._query.first()
            if (
                found is not None
                and isinstance(found, Conversation)
                and found.id == conv_id
                and found.user_id == owner.id
            ):
                db.query(Message).filter(Message.conversation_id == conv_id).delete()
                db.query(Conversation).filter(Conversation.id == conv_id).delete()
                db.commit()
                _reuse(db, conv_id, other.id, title="Other persona")
            return found

        def __getattr__(self, name):
            return getattr(self._query, name)

    original_query = personas.db.query

    def wrapped_query(*args, **kwargs):
        return _Query(original_query(*args, **kwargs))

    personas.db.query = wrapped_query
    try:
        result = personas.set_conversation_persona(conv_id, persona.id, owner.id)
    finally:
        personas.db.query = original_query
    assert result is None
    stolen = db.query(Conversation).filter_by(id=conv_id).one()
    assert stolen.user_id == other.id
    assert stolen.persona_id is None
    assert original_first is None


def test_add_message_reload_is_scoped_to_owner(db):
    owner, _ = _user(db, "refresh-owner@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    message = chat.add_message(
        conv.id, "user", "hello", user_id=owner.id, created_at=conv.created_at
    )
    assert message.content == "hello"
    loaded = chat._message_for_owner(message.id, conv.id, owner.id, conv.created_at)
    assert loaded is not None
    other, _ = _user(db, "refresh-other@example.com")
    assert chat._message_for_owner(message.id, conv.id, other.id, conv.created_at) is None


def test_post_commit_message_reload_is_owner_scoped_sql(db):
    owner, _ = _user(db, "sql-reload-owner@example.com")
    conv = ChatService(db).create_conversation(owner.id)
    statements = []
    commit_positions = []
    engine = db.get_bind()

    def before_cursor_execute(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    def after_commit(_session):
        commit_positions.append(len(statements))

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    event.listen(db, "after_commit", after_commit)
    try:
        ChatService(db).add_message(
            conv.id,
            "user",
            "capture reload SQL",
            user_id=owner.id,
            created_at=conv.created_at,
        )
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)
        event.remove(db, "after_commit", after_commit)

    post_commit_selects = [
        statement
        for statement in statements[commit_positions[-1]:]
        if statement.lstrip().upper().startswith("SELECT")
    ]
    assert len(post_commit_selects) == 1
    reload_sql = post_commit_selects[0].upper()
    assert "JOIN CONVERSATIONS" in reload_sql
    assert "MESSAGES.ID =" in reload_sql
    assert "CONVERSATIONS.USER_ID =" in reload_sql
    assert "CONVERSATIONS.CREATED_AT =" in reload_sql


def test_cross_user_cannot_pin_export_or_scope(client, db):
    owner, owner_token = _user(db, "iso-owner@example.com")
    _, other_token = _user(db, "iso-other@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id

    pin = client.patch(
        f"/api/chat/conversations/{conv_id}/pin",
        cookies={"session_token": other_token},
    )
    export = client.get(
        f"/api/chat/conversations/{conv_id}/export?format=json",
        cookies={"session_token": other_token},
    )
    scope = client.patch(
        f"/api/chat/conversations/{conv_id}/document-scope",
        json={"document_scope": [{"type": "document", "id": 1}]},
        cookies={"session_token": other_token},
    )
    persona = client.patch(
        f"/api/chat/conversations/{conv_id}/persona",
        json={"persona_id": None},
        cookies={"session_token": other_token},
    )
    assert pin.status_code == 404
    assert export.status_code == 404
    assert scope.status_code == 404
    assert persona.status_code == 404
    own = client.get(
        f"/api/chat/conversations/{conv_id}",
        cookies={"session_token": owner_token},
    )
    assert own.status_code == 200
    assert own.json()["conversation"]["pinned"] is False


def _same_user_reuse(db, conversation_id, user_id, title="Same user reuse"):
    db.query(Message).filter(Message.conversation_id == conversation_id).delete()
    db.query(Conversation).filter(Conversation.id == conversation_id).delete()
    db.commit()
    return _reuse(db, conversation_id, user_id, title=title)


def test_same_user_pin_rejects_stale_created_at_after_id_reuse(db):
    owner, _ = _user(db, "same-pin@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    stale = conv.created_at
    original_get = ChatService.get_conversation

    def steal(self, conversation_id, user_id):
        found = original_get(self, conversation_id, user_id)
        if found is not None and conversation_id == conv_id and user_id == owner.id:
            _same_user_reuse(db, conv_id, owner.id, title="Reused pin")
        return found

    with patch.object(ChatService, "get_conversation", steal):
        result = chat.toggle_pin(conv_id, owner.id)
    assert result is None
    reused = db.query(Conversation).filter_by(id=conv_id).one()
    assert reused.user_id == owner.id
    assert reused.pinned is False
    assert reused.created_at != stale


def test_same_user_document_scope_rejects_stale_created_at_after_id_reuse(db):
    owner, _ = _user(db, "same-scope@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    stale = conv.created_at
    original_get = ChatService.get_conversation

    def steal(self, conversation_id, user_id):
        found = original_get(self, conversation_id, user_id)
        if found is not None and conversation_id == conv_id and user_id == owner.id:
            _same_user_reuse(db, conv_id, owner.id, title="Reused scope")
        return found

    with patch.object(ChatService, "get_conversation", steal):
        result = chat.set_document_scope(
            conv_id, owner.id, '[{"type":"document","id":1}]'
        )
    assert result is None
    reused = db.query(Conversation).filter_by(id=conv_id).one()
    assert reused.user_id == owner.id
    assert reused.document_scope is None
    assert reused.created_at != stale


def test_same_user_persona_rejects_stale_created_at_after_id_reuse(db):
    owner, _ = _user(db, "same-persona@example.com")
    chat = ChatService(db)
    personas = PersonaService(db)
    persona = personas.create_persona(owner.id, "Mine", "Prompt")
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    stale = conv.created_at

    class _Query:
        def __init__(self, query):
            self._query = query

        def filter(self, *args, **kwargs):
            self._query = self._query.filter(*args, **kwargs)
            return self

        def first(self):
            found = self._query.first()
            if (
                found is not None
                and isinstance(found, Conversation)
                and found.id == conv_id
                and found.user_id == owner.id
            ):
                _same_user_reuse(db, conv_id, owner.id, title="Reused persona")
            return found

        def __getattr__(self, name):
            return getattr(self._query, name)

    original_query = personas.db.query

    def wrapped_query(*args, **kwargs):
        return _Query(original_query(*args, **kwargs))

    personas.db.query = wrapped_query
    try:
        result = personas.set_conversation_persona(conv_id, persona.id, owner.id)
    finally:
        personas.db.query = original_query
    assert result is None
    reused = db.query(Conversation).filter_by(id=conv_id).one()
    assert reused.user_id == owner.id
    assert reused.persona_id is None
    assert reused.created_at != stale


def test_same_user_export_rejects_stale_created_at_after_id_reuse(db):
    owner, _ = _user(db, "same-export@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    chat.add_message(
        conv.id, "user", "original secret", user_id=owner.id, created_at=conv.created_at
    )
    conv_id = conv.id
    stale = conv.created_at
    _same_user_reuse(db, conv_id, owner.id, title="Reused export")
    reused = db.query(Conversation).filter_by(id=conv_id).one()
    chat.add_message(
        reused.id,
        "user",
        "replacement secret",
        user_id=owner.id,
        created_at=reused.created_at,
    )
    assert chat.get_owned_messages(conv_id, owner.id, stale) is None
    exported = ExportService(db).export_json(conv_id, owner.id)
    assert exported is not None
    contents = [msg["content"] for msg in exported["messages"]]
    assert contents == ["replacement secret"]
    assert "original secret" not in contents


def test_same_user_add_message_rejects_stale_created_at_after_id_reuse(db):
    owner, _ = _user(db, "same-write@example.com")
    chat = ChatService(db)
    conv = chat.create_conversation(owner.id)
    conv_id = conv.id
    stale = conv.created_at
    _same_user_reuse(db, conv_id, owner.id, title="Reused write")
    with pytest.raises(ConversationUnavailable):
        chat.add_message(
            conv_id, "user", "stale write", user_id=owner.id, created_at=stale
        )
    leaked = db.query(Message).filter(Message.content == "stale write").count()
    assert leaked == 0
    reused = db.query(Conversation).filter_by(id=conv_id).one()
    assert reused.created_at != stale
