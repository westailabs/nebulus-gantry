"""Acceptance tests for Phase 0 write gates."""
import os
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.schemas.dispatch import DispatchRequest  # noqa: E402
from backend.services.audit_service import AuditWriteError  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.conversation_router import ConversationRouter  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    get_preview_store,
    reset_preview_store,
)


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
    reset_preview_store()
    yield TestSessionLocal
    app.dependency_overrides.pop(get_db, None)
    reset_preview_store()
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


@pytest.fixture
def admin_user(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="admin@test.com",
        password="adminpass123",
        display_name="Admin",
        role="admin",
    )
    token = auth.create_session(user.id)
    return user, token


@pytest.fixture
def regular_user(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="user@test.com",
        password="userpass123",
        display_name="User",
        role="user",
    )
    token = auth.create_session(user.id)
    return user, token


def _auth_client(client, token):
    client.cookies.set("session_token", token)
    return client


async def _collect(agen):
    return [event async for event in agen]


class TestChatDispatchGate:
    @pytest.mark.asyncio
    async def test_dispatch_without_preview_errors(self):
        router = ConversationRouter()
        events = await _collect(
            router.route_message(
                DispatchRequest(user_message="run tests in nebulus-core")
            )
        )
        types = [e.type for e in events]
        assert "error" in types
        assert any("preview_id" in (e.content or "") for e in events if e.type == "error")

    @pytest.mark.asyncio
    async def test_halt_without_preview_errors(self):
        router = ConversationRouter()
        events = await _collect(
            router.route_message(DispatchRequest(user_message="halt all tasks"))
        )
        assert any(e.type == "error" for e in events)


class TestOrchestratorYamlGate:
    def test_rejects_raw_workflow_yaml(self, client, admin_user):
        _auth_client(client, admin_user[1])
        resp = client.post(
            "/api/orchestrator/jobs",
            json={"workflow_yaml": "steps: []", "inputs": {}},
        )
        assert resp.status_code == 400
        assert "workflow_yaml" in resp.json()["detail"]


class TestMcpGates:
    def test_execute_requires_auth(self, client):
        resp = client.post(
            "/api/mcp/tools/execute",
            json={"name": "search_docs", "args": {}},
        )
        assert resp.status_code == 401

    def test_write_without_preview_forbidden(self, client, regular_user):
        from backend.routers import mcp as mcp_router

        _auth_client(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "write_file", "mutating": True}]
        )
        inst.execute_tool = AsyncMock(return_value={"ok": True})
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/execute",
                json={"name": "write_file", "args": {"path": "x"}},
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 403

    def test_read_with_auth_ok(self, client, regular_user):
        from backend.routers import mcp as mcp_router

        _auth_client(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "list_files", "read_only": True}]
        )
        inst.execute_tool = AsyncMock(return_value={"files": []})
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/execute",
                json={"name": "list_files", "args": {}},
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 200
        assert resp.json()["result"]["files"] == []


class TestAuditFailClosed:
    def test_execute_refused_when_audit_fails(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth_client(client, token)
        store = get_preview_store()
        preview = store.create(
            "overlord.dispatch",
            {
                "task": "t",
                "steps": [],
                "scope": {},
                "estimated_duration": 0,
                "requires_approval": False,
            },
            created_by=user.id,
            created_by_role=user.role,
        )
        store.approve(
            preview.preview_id, actor_id=user.id, actor_role=user.role
        )
        svc = MagicMock()
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            with patch(
                "backend.routers.overlord.AuditService.record_required",
                side_effect=AuditWriteError("boom"),
            ):
                resp = client.post(
                    "/api/overlord/dispatch/execute",
                    json={
                        "preview_id": preview.preview_id,
                        "content_hash": preview.content_hash,
                    },
                )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert resp.status_code == 503
        svc.execute_preview.assert_not_called()


class TestNoMemoryGraphSideEffects:
    def test_question_does_not_write_ltm_or_graph(self, client, regular_user, db):
        _auth_client(client, regular_user[1])
        from backend.services.chat_service import ChatService

        chat = ChatService(db)
        conv = chat.create_conversation(regular_user[0].id, "Phase0")

        mock_memory = MagicMock()
        mock_memory.search_similar = AsyncMock(return_value=[])
        mock_memory.embed_message = AsyncMock()
        mock_graph = MagicMock()
        mock_graph.extract_entities = MagicMock(return_value=[])
        mock_graph.get_related = MagicMock(return_value=[])
        mock_graph.add_fact = MagicMock()
        mock_graph.save = MagicMock()

        async def fake_stream(messages, **kwargs):
            yield "hello"

        with patch(
            "backend.routers.chat._create_memory_service",
            return_value=mock_memory,
        ), patch(
            "backend.routers.chat._create_graph_service",
            return_value=mock_graph,
        ), patch("backend.routers.chat.LLMService") as llm_cls:
            llm = MagicMock()
            llm.stream_chat = MagicMock(side_effect=fake_stream)
            llm_cls.return_value = llm
            resp = client.post(
                f"/api/chat/conversations/{conv.id}/messages",
                json={"content": "What is Phase 0?"},
            )
            _ = resp.text

        mock_memory.embed_message.assert_not_called()
        mock_graph.add_fact.assert_not_called()
        mock_graph.save.assert_not_called()


class TestPreviewHashBinding:
    def test_hash_mismatch_on_execute(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth_client(client, token)
        store = get_preview_store()
        preview = store.create(
            "overlord.dispatch",
            {
                "task": "t",
                "steps": [],
                "scope": {},
                "estimated_duration": 0,
                "requires_approval": False,
            },
            created_by=user.id,
            created_by_role=user.role,
        )
        store.approve(
            preview.preview_id, actor_id=user.id, actor_role=user.role
        )
        svc = MagicMock()
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            resp = client.post(
                "/api/overlord/dispatch/execute",
                json={
                    "preview_id": preview.preview_id,
                    "content_hash": "0" * 64,
                },
            )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert resp.status_code == 400
        assert "hash" in resp.json()["detail"].lower()
        svc.execute_preview.assert_not_called()
