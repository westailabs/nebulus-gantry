"""Tests for chat routes (conversations CRUD, message streaming)."""
import json
import os
from datetime import datetime, timezone
from unittest.mock import patch, AsyncMock, MagicMock

# Set test database URL before any backend imports to avoid the module-level
# create_all in dependencies.py trying to open the default sqlite file.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.models.session import Session  # noqa: E402, F401
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.chat_service import ChatService  # noqa: E402
from backend.services.persona_service import PersonaService  # noqa: E402
from backend.models.persona import Persona  # noqa: E402, F401


# ── Test database setup ──────────────────────────────────────────────────────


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
    """Provide a test database session."""
    session = setup_db()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    """Provide a FastAPI test client."""
    return TestClient(app)


@pytest.fixture
def test_user(db):
    """Create a regular user and return (user, session_token)."""
    auth = AuthService(db)
    user = auth.create_user(
        email="user@test.com",
        password="correctpass",
        display_name="Test User",
        role="user",
    )
    token = auth.create_session(user.id)
    return user, token


# ── Create Conversation tests ────────────────────────────────────────────────


class TestCreateConversation:
    """Test POST /api/chat/conversations."""

    def test_create_conversation(self, client, test_user):
        """POST /api/chat/conversations returns 200 with title and id."""
        _, token = test_user
        response = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "id" in data
        assert data["title"] == "New Thread"

    def test_create_conversation_unauthenticated(self, client):
        """POST /api/chat/conversations without cookie returns 401."""
        response = client.post("/api/chat/conversations")
        assert response.status_code == 401


# ── List Conversations tests ─────────────────────────────────────────────────


class TestListConversations:
    """Test GET /api/chat/conversations."""

    def test_list_conversations(self, client, test_user):
        """Create 2 conversations, GET returns list of 2."""
        _, token = test_user
        client.post("/api/chat/conversations", cookies={"session_token": token})
        client.post("/api/chat/conversations", cookies={"session_token": token})

        response = client.get(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 2

    def test_list_conversations_empty(self, client, test_user):
        """GET with no conversations returns empty list."""
        _, token = test_user
        response = client.get(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert data == []


# ── Get Conversation tests ───────────────────────────────────────────────────


class TestGetConversation:
    """Test GET /api/chat/conversations/{id}."""

    def test_get_conversation_with_messages(self, client, test_user, db):
        """Create conversation + add message via ChatService, GET returns both."""
        _, token = test_user
        # Create conversation via API
        create_resp = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        conv_id = create_resp.json()["id"]

        # Add a message directly via ChatService
        user, _token = test_user
        chat_svc = ChatService(db)
        stored = db.query(Conversation).filter(Conversation.id == conv_id).one()
        chat_svc.add_message(
            stored.id,
            "user",
            "Hello",
            user_id=user.id,
            created_at=stored.created_at,
        )

        response = client.get(
            f"/api/chat/conversations/{conv_id}",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "conversation" in data
        assert "messages" in data
        assert data["conversation"]["id"] == conv_id
        assert len(data["messages"]) == 1
        assert data["messages"][0]["content"] == "Hello"
        assert data["messages"][0]["role"] == "user"

    def test_get_conversation_not_found(self, client, test_user):
        """GET with nonexistent conversation id returns 404."""
        _, token = test_user
        response = client.get(
            "/api/chat/conversations/99999",
            cookies={"session_token": token},
        )
        assert response.status_code == 404


# ── Delete Conversation tests ────────────────────────────────────────────────


class TestDeleteConversation:
    """Test DELETE /api/chat/conversations/{id}."""

    def test_delete_conversation(self, client, test_user):
        """Creates, deletes, confirms it's 404 afterwards."""
        _, token = test_user
        # Create
        create_resp = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        conv_id = create_resp.json()["id"]

        # Delete
        delete_resp = client.delete(
            f"/api/chat/conversations/{conv_id}",
            cookies={"session_token": token},
        )
        assert delete_resp.status_code == 200

        # Confirm 404
        get_resp = client.get(
            f"/api/chat/conversations/{conv_id}",
            cookies={"session_token": token},
        )
        assert get_resp.status_code == 404

    def test_delete_conversation_not_found(self, client, test_user):
        """DELETE with nonexistent conversation id returns 404."""
        _, token = test_user
        response = client.delete(
            "/api/chat/conversations/99999",
            cookies={"session_token": token},
        )
        assert response.status_code == 404


class TestDeleteConversationIfEmpty:
    """DELETE /conversations/{id}/if-empty checks and deletes in one request."""

    def test_deletes_empty_owned_conversation(self, client, test_user):
        _, token = test_user
        created = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        ).json()
        response = client.request(
            "DELETE",
            f"/api/chat/conversations/{created['id']}/if-empty",
            cookies={"session_token": token},
            json={
                "title": created["title"],
                "pinned": created["pinned"],
                "persona_id": created["persona_id"],
                "document_scope": created["document_scope"],
                "updated_at": created["updated_at"],
            },
        )
        assert response.status_code == 200
        assert response.json() == {"deleted": True}
        missing = client.get(
            f"/api/chat/conversations/{created['id']}",
            cookies={"session_token": token},
        )
        assert missing.status_code == 404

    def test_keeps_conversation_when_scope_changes(self, client, test_user):
        _, token = test_user
        created = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        ).json()
        scope = client.patch(
            f"/api/chat/conversations/{created['id']}/document-scope",
            cookies={"session_token": token},
            json={"document_scope": [{"type": "document", "id": 1}]},
        )
        assert scope.status_code == 200
        response = client.request(
            "DELETE",
            f"/api/chat/conversations/{created['id']}/if-empty",
            cookies={"session_token": token},
            json={
                "title": created["title"],
                "pinned": created["pinned"],
                "persona_id": created["persona_id"],
                "document_scope": created["document_scope"],
                "updated_at": created["updated_at"],
            },
        )
        assert response.status_code == 200
        assert response.json() == {"deleted": False}
        still_there = client.get(
            f"/api/chat/conversations/{created['id']}",
            cookies={"session_token": token},
        )
        assert still_there.status_code == 200

    def test_requires_authentication(self, client):
        response = client.request(
            "DELETE",
            "/api/chat/conversations/1/if-empty",
            json={
                "title": "New Thread",
                "pinned": False,
                "persona_id": None,
                "document_scope": None,
                "updated_at": "2026-01-01T00:00:00Z",
            },
        )
        assert response.status_code == 401


# ── Send Message tests ───────────────────────────────────────────────────────


class TestSendMessage:
    """Test POST /api/chat/conversations/{id}/messages."""

    def test_send_message_streams_response(self, client, test_user):
        """POST returns streaming response with mocked LLM/Memory/Graph services."""
        _, token = test_user
        # Create a conversation first
        create_resp = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        conv_id = create_resp.json()["id"]

        async def fake_stream(messages, model="default", temperature=None):
            yield "Hello "
            yield "world"

        with patch("backend.routers.chat.LLMService") as MockLLM, \
             patch("backend.routers.chat._create_memory_service") as mock_mem_factory, \
             patch("backend.routers.chat._create_graph_service") as mock_graph_factory:
            # Mock MemoryService
            mock_mem = MagicMock()
            mock_mem.search_similar = AsyncMock(return_value=[])
            mock_mem.embed_message = AsyncMock()
            mock_mem_factory.return_value = mock_mem

            # Mock GraphService
            mock_graph = MagicMock()
            mock_graph.extract_entities.return_value = []
            mock_graph.get_related.return_value = []
            mock_graph_factory.return_value = mock_graph

            # Mock LLMService
            mock_llm = MagicMock()
            mock_llm.stream_chat = fake_stream
            mock_llm.last_usage = {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            }
            MockLLM.return_value = mock_llm

            response = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                json={"content": "Hi there"},
                cookies={"session_token": token},
            )
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            body = response.text
            assert "Hello " in body
            assert "world" in body
            # Verify metadata SSE event is present
            assert "event: done" in body
            # Extract the metadata JSON from the done event
            lines = body.split("\n")
            for i, line in enumerate(lines):
                if line.strip() == "event: done":
                    # The data line follows the event line
                    data_line = lines[i + 1]
                    assert data_line.startswith("data: ")
                    meta = json.loads(data_line[6:])
                    assert "generation_time_ms" in meta
                    assert meta["prompt_tokens"] == 10
                    assert meta["completion_tokens"] == 5
                    assert meta["total_tokens"] == 15
                    assert "tokens_per_second" in meta
                    break

    def test_send_message_estimates_tokens_when_no_usage(self, client, test_user):
        """When LLM doesn't return usage, tokens are estimated from text length."""
        _, token = test_user
        create_resp = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        )
        conv_id = create_resp.json()["id"]

        async def fake_stream(messages, model="default", temperature=None):
            yield "Hello world"

        with patch("backend.routers.chat.LLMService") as MockLLM, \
             patch("backend.routers.chat._create_memory_service") as mock_mem_factory, \
             patch("backend.routers.chat._create_graph_service") as mock_graph_factory:
            mock_mem = MagicMock()
            mock_mem.search_similar = AsyncMock(return_value=[])
            mock_mem.embed_message = AsyncMock()
            mock_mem_factory.return_value = mock_mem

            mock_graph = MagicMock()
            mock_graph.extract_entities.return_value = []
            mock_graph.get_related.return_value = []
            mock_graph_factory.return_value = mock_graph

            mock_llm = MagicMock()
            mock_llm.stream_chat = fake_stream
            mock_llm.last_usage = None  # No usage from API
            MockLLM.return_value = mock_llm

            response = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                json={"content": "Hi there"},
                cookies={"session_token": token},
            )
            body = response.text
            assert "event: done" in body
            lines = body.split("\n")
            for i, line in enumerate(lines):
                if line.strip() == "event: done":
                    data_line = lines[i + 1]
                    assert data_line.startswith("data: ")
                    meta = json.loads(data_line[6:])
                    assert meta.get("tokens_estimated") is True
                    assert meta["prompt_tokens"] > 0
                    assert meta["completion_tokens"] > 0
                    assert meta["total_tokens"] == meta["prompt_tokens"] + meta["completion_tokens"]
                    assert "tokens_per_second" in meta
                    break

    def test_send_message_to_nonexistent_conversation(self, client, test_user):
        """POST to nonexistent conversation returns 404."""
        _, token = test_user

        with patch("backend.routers.chat.LLMService"), \
             patch("backend.routers.chat._create_memory_service"), \
             patch("backend.routers.chat._create_graph_service"):
            response = client.post(
                "/api/chat/conversations/99999/messages",
                json={"content": "Hello"},
                cookies={"session_token": token},
            )
            assert response.status_code == 404

    def test_send_message_unauthenticated(self, client):
        """POST without cookie returns 401."""
        response = client.post(
            "/api/chat/conversations/1/messages",
            json={"content": "Hello"},
        )
        assert response.status_code == 401

    def test_send_404s_when_conversation_deleted_after_user_message(
        self, client, test_user, db
    ):
        """A delete after the user row is saved must not stream history or 500."""
        user, token = test_user
        conv_id = _create_conversation(client, token)
        _send_while(client, token, conv_id, db, _delete_owned(user.id))
        db.expire_all()
        assert db.query(Message).count() == 0

    def test_send_does_not_return_history_from_a_reused_conversation_id(
        self, client, test_user, db
    ):
        """A reused id must not leak the new owner's messages or store a reply there."""
        user, token = test_user
        conv_id = _create_conversation(client, token)
        response = _send_while(client, token, conv_id, db, _reuse_owned(user.id))
        assert response.status_code == 404
        assert "FOREIGN-SECRET" not in response.text
        db.expire_all()
        contents = [row.content for row in db.query(Message).all()]
        assert contents == ["FOREIGN-SECRET"]

    def test_send_ends_cleanly_when_conversation_is_reused_mid_stream(
        self, client, test_user, db
    ):
        """A delete after streaming starts must not yield foreign history or 500."""
        user, token = test_user
        conv_id = _create_conversation(client, token)

        async def fake_stream(messages, model="default", temperature=None):
            assert all(item.get("content") != "FOREIGN-SECRET" for item in messages)
            _reuse_owned(user.id)(db, conv_id, user.id)
            yield "should-not-leave-the-server"
            yield "FOREIGN-SECRET"

        response = _send_stream(client, token, conv_id, fake_stream)
        assert response.status_code == 200
        assert "FOREIGN-SECRET" not in response.text
        assert "should-not-leave-the-server" not in response.text
        assert "event: error" in response.text
        db.expire_all()
        contents = [row.content for row in db.query(Message).all()]
        assert contents == ["FOREIGN-SECRET"]

    def test_non_foreign_key_integrity_error_is_not_a_missing_conversation(
        self, client, test_user
    ):
        """A unique violation during save must not be reported as 404."""
        from sqlalchemy.exc import IntegrityError

        _user, token = test_user
        conv_id = _create_conversation(client, token)

        def boom(*args, **kwargs):
            raise IntegrityError("INSERT", {}, _UniqueError())

        with patch("backend.routers.chat.ChatService.add_message", boom):
            with pytest.raises(IntegrityError):
                client.post(
                    f"/api/chat/conversations/{conv_id}/messages",
                    json={"content": "Hi there"},
                    cookies={"session_token": token},
                )


class _UniqueError(Exception):
    pgcode = "23505"

    def __str__(self):
        return "duplicate key value violates unique constraint"


def _create_conversation(client, token) -> int:
    response = client.post("/api/chat/conversations", cookies={"session_token": token})
    assert response.status_code == 200
    return response.json()["id"]


def _send_while(client, token, conv_id, db, before_reads):
    def memory_factory(user_id):
        before_reads(db, conv_id, user_id)
        db.expire_all()
        mock_mem = MagicMock()
        mock_mem.search_similar = AsyncMock(return_value=[])
        return mock_mem

    with patch("backend.routers.chat.LLMService") as mock_llm_cls, \
         patch("backend.routers.chat._create_memory_service", memory_factory), \
         patch("backend.routers.chat._create_graph_service") as graph_factory:
        mock_graph = MagicMock()
        mock_graph.extract_entities.return_value = []
        mock_graph.get_related.return_value = []
        graph_factory.return_value = mock_graph
        mock_llm = MagicMock()
        mock_llm.stream_chat = AsyncMock()
        mock_llm_cls.return_value = mock_llm
        response = client.post(
            f"/api/chat/conversations/{conv_id}/messages",
            json={"content": "Hi there"},
            cookies={"session_token": token},
        )
    assert response.status_code == 404
    assert response.json()["detail"] == "Conversation not found"
    assert "FOREIGN-SECRET" not in response.text
    mock_llm.stream_chat.assert_not_called()
    return response


def _send_stream(client, token, conv_id, fake_stream):
    with patch("backend.routers.chat.LLMService") as mock_llm_cls, \
         patch("backend.routers.chat._create_memory_service") as mem_factory, \
         patch("backend.routers.chat._create_graph_service") as graph_factory:
        mock_mem = MagicMock()
        mock_mem.search_similar = AsyncMock(return_value=[])
        mem_factory.return_value = mock_mem
        mock_graph = MagicMock()
        mock_graph.extract_entities.return_value = []
        mock_graph.get_related.return_value = []
        graph_factory.return_value = mock_graph
        mock_llm = MagicMock()
        mock_llm.stream_chat = fake_stream
        mock_llm_cls.return_value = mock_llm
        return client.post(
            f"/api/chat/conversations/{conv_id}/messages",
            json={"content": "Hi there"},
            cookies={"session_token": token},
        )


def _delete_owned(owner_id):
    def before_reads(db, conversation_id, user_id):
        assert user_id == owner_id
        assert ChatService(db).delete_conversation(conversation_id, user_id)

    return before_reads


def _reuse_owned(owner_id):
    def before_reads(db, conversation_id, user_id):
        assert user_id == owner_id
        chat = ChatService(db)
        assert chat.delete_conversation(conversation_id, user_id)
        other = AuthService(db).create_user(
            email=f"other-send-{conversation_id}@test.com",
            password="correctpass",
            display_name="Other",
        )
        db.add(Conversation(
            id=conversation_id,
            user_id=other.id,
            title="Other thread",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        db.commit()
        db.add(Message(
            conversation_id=conversation_id,
            role="user",
            content="FOREIGN-SECRET",
        ))
        db.commit()

    return before_reads


# ── Default / CPA system prompt tests ────────────────────────────────────────


def _capture_send(client, token, conv_id, mock_llm_cls, mem_factory, graph_factory):
    """POST a message and return the system prompt sent to the LLM."""
    captured = {}

    async def fake_stream(messages, model="default", temperature=None):
        captured["messages"] = messages
        captured["temperature"] = temperature
        yield "ok"

    mock_mem = MagicMock()
    mock_mem.search_similar = AsyncMock(return_value=[])
    mock_mem.embed_message = AsyncMock()
    mem_factory.return_value = mock_mem

    mock_graph = MagicMock()
    mock_graph.extract_entities.return_value = []
    mock_graph.get_related.return_value = []
    graph_factory.return_value = mock_graph

    mock_llm = MagicMock()
    mock_llm.stream_chat = fake_stream
    mock_llm.last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    mock_llm_cls.return_value = mock_llm

    response = client.post(
        f"/api/chat/conversations/{conv_id}/messages",
        json={"content": "Hello"},
        cookies={"session_token": token},
    )
    assert response.status_code == 200
    system = captured["messages"][0]
    assert system["role"] == "system"
    return system["content"], captured["temperature"]


class TestDefaultPersonaSystemPrompt:
    """Null persona_id must use the CPA / system default, never the Moto fallback."""

    def test_null_persona_uses_fixture_prompt_when_none_seeded(self, client, test_user):
        _, token = test_user
        conv_id = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()["id"]

        with patch("backend.routers.chat.LLMService") as MockLLM, \
             patch("backend.routers.chat._create_memory_service") as mock_mem, \
             patch("backend.routers.chat._create_graph_service") as mock_graph:
            prompt, _ = _capture_send(client, token, conv_id, MockLLM, mock_mem, mock_graph)

        assert "You are Moto" not in prompt
        assert "CPA Assistant" in prompt
        assert "Knowledge Vault" in prompt
        assert "environment variables" in prompt

    def test_null_persona_uses_seeded_default(self, client, db, test_user):
        user, token = test_user
        PersonaService(db).create_persona(
            None, "CPA Assistant", "SEEDED_CPA_PROMPT", is_default=True, temperature=0.4
        )
        # Create the conversation *after* the default exists so persona_id is set,
        # then clear it to simulate a legacy thread with persona_id NULL.
        conv_id = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()["id"]
        conv = db.get(Conversation, conv_id)
        conv.persona_id = None
        db.commit()

        with patch("backend.routers.chat.LLMService") as MockLLM, \
             patch("backend.routers.chat._create_memory_service") as mock_mem, \
             patch("backend.routers.chat._create_graph_service") as mock_graph:
            prompt, temperature = _capture_send(
                client, token, conv_id, MockLLM, mock_mem, mock_graph
            )

        assert prompt.startswith("SEEDED_CPA_PROMPT")
        assert "You are Moto" not in prompt
        assert temperature == pytest.approx(0.4)

    def test_explicit_persona_wins_over_default(self, client, db, test_user):
        _, token = test_user
        svc = PersonaService(db)
        svc.create_persona(None, "CPA Assistant", "SEEDED_CPA_PROMPT", is_default=True)
        other = svc.create_persona(None, "Tax Reviewer", "TAX_REVIEWER_PROMPT", is_default=False)

        conv_id = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()["id"]
        client.patch(
            f"/api/chat/conversations/{conv_id}/persona",
            json={"persona_id": other.id},
            cookies={"session_token": token},
        )

        with patch("backend.routers.chat.LLMService") as MockLLM, \
             patch("backend.routers.chat._create_memory_service") as mock_mem, \
             patch("backend.routers.chat._create_graph_service") as mock_graph:
            prompt, _ = _capture_send(client, token, conv_id, MockLLM, mock_mem, mock_graph)

        assert prompt.startswith("TAX_REVIEWER_PROMPT")
        assert "SEEDED_CPA_PROMPT" not in prompt

    def test_create_conversation_assigns_default(self, client, db, test_user):
        _, token = test_user
        default = PersonaService(db).create_persona(
            None, "CPA Assistant", "SEEDED_CPA_PROMPT", is_default=True
        )
        data = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()
        assert data["persona_id"] == default.id
        assert data["persona_name"] == "CPA Assistant"
