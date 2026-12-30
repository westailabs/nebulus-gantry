"""Regression tests for PR #17 Phase 0 review fix round.

Each test is named for the finding it covers (B1, B2, S-*). Tests must fail
on d13d44e (pre-fix) and pass after the fix-round changes.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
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
from backend.services.mcp_gate import is_write_tool  # noqa: E402
from backend.services.overlord_service import OverlordService  # noqa: E402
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


def _auth(client, token):
    client.cookies.set("session_token", token)
    return client


async def _collect(agen):
    return [event async for event in agen]


def _approved_dispatch(task: str, user):
    store = get_preview_store()
    preview = store.create(
        "overlord.dispatch",
        {"task": task},
        created_by=user.id,
        created_by_role=user.role,
    )
    store.approve(preview.preview_id, actor_id=user.id, actor_role=user.role)
    return preview


# ── B1: frozen payload only ─────────────────────────────────────────────────


class TestB1FrozenPayloadOnly:
    @pytest.mark.asyncio
    async def test_b1_dispatch_uses_frozen_task_not_live_message(self, admin_user):
        """Preview task A + live message B → dispatch runs A, never B."""
        user, _ = admin_user
        task_a = "run unit tests in nebulus-core"
        task_b = "deploy to production nebulus-core"
        preview = _approved_dispatch(task_a, user)

        router = ConversationRouter()
        request = DispatchRequest(
            user_message=task_b,
            preview_id=preview.preview_id,
            content_hash=preview.content_hash,
        )
        mock_svc = MagicMock()
        mock_svc.run_governance_check.return_value = {
            "approved": True,
            "violations": [],
        }
        mock_svc.dispatch_from_chat.return_value = {
            "status": "completed",
            "task_id": "t1",
            "reason": "ok",
        }
        with patch(
            "backend.services.overlord_service.get_overlord_service",
            return_value=mock_svc,
        ):
            events = await _collect(router.route_message(request, actor=user))

        mock_svc.run_governance_check.assert_called_once_with(task_a, None)
        dispatched = mock_svc.dispatch_from_chat.call_args[0][0]
        assert dispatched.user_message == task_a
        assert dispatched.user_message != task_b
        assert any(e.type == "result" for e in events)


# ── B2: ownership ───────────────────────────────────────────────────────────


class TestB2PreviewOwnership:
    @pytest.mark.asyncio
    async def test_b2_regular_user_cannot_spend_admin_preview(
        self, admin_user, regular_user
    ):
        admin, _ = admin_user
        user, _ = regular_user
        preview = _approved_dispatch("admin only task in nebulus-core", admin)

        router = ConversationRouter()
        request = DispatchRequest(
            user_message="admin only task in nebulus-core",
            preview_id=preview.preview_id,
            content_hash=preview.content_hash,
        )
        mock_svc = MagicMock()
        mock_svc.run_governance_check.return_value = {
            "approved": True,
            "violations": [],
        }
        with patch(
            "backend.services.overlord_service.get_overlord_service",
            return_value=mock_svc,
        ):
            events = await _collect(router.route_message(request, actor=user))

        mock_svc.dispatch_from_chat.assert_not_called()
        assert any(e.type == "error" for e in events)

    def test_b2_chat_dispatch_api_enforces_ownership(
        self, client, admin_user, regular_user
    ):
        admin, _ = admin_user
        _, user_token = regular_user
        preview = _approved_dispatch("secret admin task nebulus-core", admin)
        _auth(client, user_token)
        with patch(
            "backend.services.conversation_router.get_conversation_router"
        ) as gr:
            # Use real router so ownership is exercised.
            gr.return_value = ConversationRouter()
            with patch(
                "backend.services.overlord_service.get_overlord_service"
            ) as gs:
                mock_svc = MagicMock()
                mock_svc.run_governance_check.return_value = {
                    "approved": True,
                    "violations": [],
                }
                gs.return_value = mock_svc
                with patch(
                    "backend.config.settings.overlord_routing_enabled", True
                ):
                    resp = client.post(
                        "/api/chat/dispatch",
                        json={
                            "user_message": "secret admin task nebulus-core",
                            "preview_id": preview.preview_id,
                            "content_hash": preview.content_hash,
                        },
                    )
        assert resp.status_code == 200
        body = resp.text
        assert "error" in body.lower() or "owner" in body.lower() or "failed" in body.lower()
        mock_svc.dispatch_from_chat.assert_not_called()


# ── S-approve: distinct approve step ─────────────────────────────────────────


class TestSApproveDistinctStep:
    def test_s_approve_execute_without_approve_rejected(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth(client, token)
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
        # Intentionally NOT approved.
        svc = MagicMock()
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            resp = client.post(
                "/api/overlord/dispatch/execute",
                json={
                    "preview_id": preview.preview_id,
                    "content_hash": preview.content_hash,
                },
            )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert resp.status_code == 403
        svc.execute_preview.assert_not_called()

    def test_s_approve_create_then_approve_then_execute(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth(client, token)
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
        svc = MagicMock()
        svc.approve_preview.side_effect = lambda *a, **k: store.approve(
            preview.preview_id,
            actor_id=user.id,
            actor_role=user.role,
            expected_hash=preview.content_hash,
        ).to_dict()
        svc.execute_preview.return_value = {
            "status": "success",
            "steps": [],
            "reason": "",
            "preview_id": preview.preview_id,
            "content_hash": preview.content_hash,
        }
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            approve = client.post(
                f"/api/overlord/previews/{preview.preview_id}/approve",
                json={"content_hash": preview.content_hash, "confirm": True},
            )
            assert approve.status_code == 200
            assert approve.json()["state"] == "approved"
            execute = client.post(
                "/api/overlord/dispatch/execute",
                json={
                    "preview_id": preview.preview_id,
                    "content_hash": preview.content_hash,
                },
            )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert execute.status_code == 200
        svc.execute_preview.assert_called_once()


# ── S-halt: shared preview flow ──────────────────────────────────────────────


class TestSHaltPreviewFlow:
    def test_s_halt_admin_requires_preview(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        _auth(client, admin_user[1])
        svc = MagicMock()
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            # Missing body / preview_id → 422
            resp = client.post("/api/overlord/halt", json={})
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert resp.status_code == 422
        svc.execute_halt_preview.assert_not_called()

    def test_s_halt_mint_preview_and_execute(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth(client, token)
        store = get_preview_store()
        created = {
            "preview_id": "will-be-replaced",
            "content_hash": "",
            "action_type": "overlord.halt",
            "payload": {"command": "halt", "reason": "halt"},
            "expires_at": "2099-01-01T00:00:00+00:00",
            "state": "created",
            "created_by": user.id,
        }

        def _create_halt(**kwargs):
            preview = store.create(
                "overlord.halt",
                {"command": "halt", "reason": kwargs.get("reason", "halt")},
                created_by=user.id,
                created_by_role=user.role,
            )
            created["preview_id"] = preview.preview_id
            created["content_hash"] = preview.content_hash
            return {
                "preview_id": preview.preview_id,
                "content_hash": preview.content_hash,
                "action_type": preview.action_type,
                "payload": preview.payload,
                "expires_at": preview.expires_at.isoformat(),
                "state": preview.state,
                "created_by": preview.created_by,
            }

        svc = MagicMock()
        svc.create_halt_preview.side_effect = _create_halt
        svc.approve_preview.side_effect = lambda pid, **k: store.approve(
            pid, actor_id=user.id, actor_role=user.role, expected_hash=k.get("content_hash")
        ).to_dict()
        svc.execute_halt_preview.return_value = {
            "message": "Halted: 1 task(s) cancelled",
            "tasks_cancelled": 1,
            "daemon_stopped": True,
        }
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            mint = client.post("/api/overlord/halt/preview", json={"reason": "halt"})
            assert mint.status_code == 200
            pid = mint.json()["preview_id"]
            ch = mint.json()["content_hash"]
            approve = client.post(
                f"/api/overlord/previews/{pid}/approve",
                json={"content_hash": ch, "confirm": True},
            )
            assert approve.status_code == 200
            halt = client.post(
                "/api/overlord/halt",
                json={"preview_id": pid, "content_hash": ch},
            )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert halt.status_code == 200
        svc.execute_halt_preview.assert_called_once()


# ── S-mcp: Gantry-owned read allowlist ───────────────────────────────────────


class TestSMcpReadAllowlist:
    def test_s_mcp_delete_file_with_read_only_meta_is_write(self):
        assert is_write_tool("delete_file", {"read_only": True}) is True

    def test_s_mcp_query_cypher_is_write(self):
        assert is_write_tool("query_cypher", {"read_only": True}) is True

    def test_s_mcp_list_and_purge_is_write(self):
        assert is_write_tool("list_and_purge", {"mutating": False}) is True

    def test_s_mcp_unknown_defaults_to_write(self):
        assert is_write_tool("totally_unknown_tool", None) is True

    def test_s_mcp_allowlisted_read_is_not_write(self):
        assert is_write_tool("list_files", {"mutating": True}) is False

    def test_s_mcp_execute_rejects_spoofed_read_only_write(
        self, client, regular_user
    ):
        from backend.routers import mcp as mcp_router

        _auth(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "delete_file", "read_only": True}]
        )
        inst.execute_tool = AsyncMock(return_value={"ok": True})
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/execute",
                json={"name": "delete_file", "args": {"path": "/tmp/x"}},
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 403
        inst.execute_tool.assert_not_called()


# ── S-audit: fail closed + validate-before-audit ─────────────────────────────


class TestSAuditFailClosed:
    def test_s_audit_validate_before_audit_on_execute(self, client, admin_user):
        """Unapproved preview fails validation before audit is written."""
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth(client, token)
        preview = get_preview_store().create(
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
        svc = MagicMock()
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            with patch(
                "backend.routers.overlord.AuditService.record_required"
            ) as audit:
                resp = client.post(
                    "/api/overlord/dispatch/execute",
                    json={"preview_id": preview.preview_id},
                )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert resp.status_code == 403
        audit.assert_not_called()
        svc.execute_preview.assert_not_called()

    def test_s_audit_chat_dispatch_refuses_when_audit_raises(
        self, client, admin_user
    ):
        user, token = admin_user
        _auth(client, token)
        # Message must classify as a write intent so preflight audit runs.
        msg = "build feature for nebulus-core"
        preview = _approved_dispatch(msg, user)
        with patch(
            "backend.routers.chat.AuditService.record_required",
            side_effect=AuditWriteError("audit down"),
        ):
            with patch(
                "backend.config.settings.overlord_routing_enabled", True
            ):
                resp = client.post(
                    "/api/chat/dispatch",
                    json={
                        "user_message": msg,
                        "preview_id": preview.preview_id,
                        "content_hash": preview.content_hash,
                    },
                )
        assert resp.status_code == 503


# ── S-gov: missing governance = deny ─────────────────────────────────────────


class TestSGovMissingDenies:
    @pytest.mark.asyncio
    async def test_s_gov_router_denies_when_governance_none(self, admin_user):
        user, _ = admin_user
        preview = _approved_dispatch("build something nebulus-core", user)
        router = ConversationRouter()
        request = DispatchRequest(
            user_message="build something nebulus-core",
            preview_id=preview.preview_id,
            content_hash=preview.content_hash,
        )
        mock_svc = MagicMock()
        mock_svc.run_governance_check.return_value = None
        with patch(
            "backend.services.overlord_service.get_overlord_service",
            return_value=mock_svc,
        ):
            events = await _collect(router.route_message(request, actor=user))
        mock_svc.dispatch_from_chat.assert_not_called()
        assert any(e.type == "error" for e in events)

    def test_s_gov_dispatch_from_chat_denies_missing(self, monkeypatch):
        import sys
        import types

        # Fake nebulus_swarm packages so the import block succeeds.
        swarm = types.ModuleType("nebulus_swarm")
        overlord = types.ModuleType("nebulus_swarm.overlord")
        dispatcher_mod = types.ModuleType("nebulus_swarm.overlord.dispatcher")
        work_queue_mod = types.ModuleType("nebulus_swarm.overlord.work_queue")
        mirrors_mod = types.ModuleType("nebulus_swarm.overlord.mirrors")
        gov_mod = types.ModuleType("nebulus_swarm.overlord.governance")
        dispatcher_mod.Dispatcher = MagicMock
        queue = MagicMock()
        queue.add_task.return_value = "task-1"
        work_queue_mod.WorkQueue = MagicMock(return_value=queue)
        mirrors_mod.MirrorManager = MagicMock
        gov_mod.GovernanceEngine = MagicMock
        for name, mod in [
            ("nebulus_swarm", swarm),
            ("nebulus_swarm.overlord", overlord),
            ("nebulus_swarm.overlord.dispatcher", dispatcher_mod),
            ("nebulus_swarm.overlord.work_queue", work_queue_mod),
            ("nebulus_swarm.overlord.mirrors", mirrors_mod),
            ("nebulus_swarm.overlord.governance", gov_mod),
        ]:
            monkeypatch.setitem(sys.modules, name, mod)

        svc = OverlordService.__new__(OverlordService)
        svc._config = SimpleNamespace(workspace_root=None, projects={})
        svc._task_parser = MagicMock()
        plan = MagicMock()
        plan.scope = None
        svc._task_parser.parse.return_value = plan
        monkeypatch.setattr(
            OverlordService, "run_governance_check", lambda self, *a, **k: None
        )

        request = SimpleNamespace(user_message="do a thing", context=None)
        result = svc.dispatch_from_chat(request)
        assert result["status"] == "failed"
        assert "Governance" in result["reason"]
        queue.transition.assert_any_call(
            "task-1", "failed", changed_by="gantry-chat",
            reason=result["reason"],
        )


# ── S-cancel / N14-5: CancelledError cleanup ─────────────────────────────────


class TestSCancelLogStreamCleanup:
    def test_s_cancel_n14_5_slot_released_on_cancelled_error(self):
        """asyncio.CancelledError must still run lines.close() + release_once()."""
        import threading

        from backend.routers.admin import _sse_log_events
        from backend.services.docker_service import (
            release_log_stream_slot,
            try_acquire_log_stream_slot,
        )

        assert try_acquire_log_stream_slot()
        released = {"n": 0}

        def release_once():
            released["n"] += 1
            release_log_stream_slot()

        stop_event = threading.Event()
        closed = {"n": 0}

        class TrackingGen:
            def __init__(self):
                self._lines = iter(["line1"])

            def __iter__(self):
                return self

            def __next__(self):
                return next(self._lines)

            def close(self):
                closed["n"] += 1

        async def cancel_to_thread(*args, **kwargs):
            raise asyncio.CancelledError()

        async def run():
            req = MagicMock()
            agen = _sse_log_events(req, "svc", stop_event, release_once)
            with patch(
                "backend.routers.admin._service_manager"
            ) as mgr, patch(
                "backend.routers.admin._watch_client_disconnect",
                new_callable=AsyncMock,
            ), patch(
                "backend.routers.admin.asyncio.to_thread",
                side_effect=cancel_to_thread,
            ):
                mgr.stream_logs.return_value = TrackingGen()
                with pytest.raises(asyncio.CancelledError):
                    await agen.__anext__()

        asyncio.run(run())
        assert released["n"] == 1
        assert closed["n"] == 1
        # Slot free again.
        assert try_acquire_log_stream_slot()
        release_log_stream_slot()


# ── N14-4: body_iterator aclose ──────────────────────────────────────────────


class TestN14BodyIteratorAclose:
    def test_n14_4_guarded_response_aclose_body_iterator(self):
        from backend.routers.admin import GuardedStreamingResponse

        closed = {"n": 0}

        async def body():
            try:
                yield "data: hi\n\n"
            finally:
                closed["n"] += 1

        # Build an async iterator with aclose tracking.
        class TrackingAiter:
            def __init__(self):
                self._gen = body()
                self.aclose_called = 0

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self._gen.__anext__()

            async def aclose(self):
                self.aclose_called += 1
                await self._gen.aclose()

        tracking = TrackingAiter()
        done = {"n": 0}
        response = GuardedStreamingResponse(
            tracking,
            media_type="text/event-stream",
            on_done=lambda: done.__setitem__("n", done["n"] + 1),
        )
        # Replace body_iterator with our tracking object.
        response.body_iterator = tracking

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                raise RuntimeError("start failed")

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
        }

        async def run():
            with pytest.raises(RuntimeError):
                await response(scope, receive, send)

        asyncio.run(run())
        assert done["n"] == 1
        assert tracking.aclose_called == 1


# ── Change-password throttle ─────────────────────────────────────────────────


class TestChangePasswordThrottle:
    def test_change_password_uses_login_throttle(
        self, client, regular_user, monkeypatch
    ):
        from backend.config import settings
        from backend.utils.rate_limit import _reset_store

        _reset_store()
        monkeypatch.setattr(settings, "login_rate_limit_enabled", True)
        monkeypatch.setattr(settings, "login_max_attempts", 3)
        _, token = regular_user
        _auth(client, token)

        for _ in range(settings.login_max_attempts):
            resp = client.post(
                "/api/auth/change-password",
                json={
                    "current_password": "wrong-password",
                    "new_password": "BrandNew1!pass",
                },
            )
            assert resp.status_code == 400

        blocked = client.post(
            "/api/auth/change-password",
            json={
                "current_password": "wrong-password",
                "new_password": "BrandNew1!pass",
            },
        )
        assert blocked.status_code == 429
        _reset_store()
