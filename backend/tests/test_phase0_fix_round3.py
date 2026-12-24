"""Regression tests for PR #17 Phase 0 fix round 3 (head c5e5151)."""
from __future__ import annotations

import asyncio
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
from backend.schemas.dispatch import DispatchContext, DispatchRequest  # noqa: E402
from backend.services.audit_service import AuditWriteError  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.cli_command_builder import (  # noqa: E402
    CliFlagPolicyError,
    SandboxContext,
    build_cli_command,
)
from backend.services.conversation_router import ConversationRouter  # noqa: E402
from backend.services.preview_store import get_preview_store, reset_preview_store  # noqa: E402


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


# ── R2: audit before approve ─────────────────────────────────────────────────


class TestR2AuditBeforeApprove:
    def test_r2_overlord_approve_audit_failure_leaves_created(
        self, client, admin_user
    ):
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
                "active_project": None,
                "token_budget": 50000,
            },
            created_by=user.id,
            created_by_role=user.role,
        )
        from backend.routers import overlord as overlord_router

        svc = MagicMock()
        svc.approve_preview.side_effect = AssertionError(
            "approve must not run when audit fails"
        )
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            with patch(
                "backend.routers.overlord.AuditService.record_required",
                side_effect=AuditWriteError("audit down"),
            ):
                resp = client.post(
                    f"/api/overlord/previews/{preview.preview_id}/approve",
                    json={"content_hash": preview.content_hash, "confirm": True},
                )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert resp.status_code == 503
        assert store.get(preview.preview_id).state == "created"
        svc.approve_preview.assert_not_called()

    def test_r2_mcp_approve_audit_failure_leaves_created(
        self, client, admin_user
    ):
        user, token = admin_user
        _auth(client, token)
        store = get_preview_store()
        preview = store.create(
            "mcp.execute_tool",
            {"name": "write_file", "args": {"path": "x"}},
            created_by=user.id,
            created_by_role=user.role,
        )
        with patch(
            "backend.routers.mcp.AuditService.record_required",
            side_effect=AuditWriteError("audit down"),
        ):
            resp = client.post(
                f"/api/mcp/tools/previews/{preview.preview_id}/approve",
                json={"content_hash": preview.content_hash, "confirm": True},
            )
        assert resp.status_code == 503
        assert store.get(preview.preview_id).state == "created"


# ── N1-MCP: writes require admin ─────────────────────────────────────────────


class TestN1McpAdminOnly:
    def test_n1_mcp_regular_user_cannot_create_write_preview(
        self, client, regular_user
    ):
        from backend.routers import mcp as mcp_router

        _auth(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "write_file", "mutating": True}]
        )
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/preview",
                json={"name": "write_file", "args": {"path": "x"}},
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 403

    def test_n1_mcp_regular_user_cannot_approve_write_preview(
        self, client, admin_user, regular_user
    ):
        admin, _ = admin_user
        store = get_preview_store()
        preview = store.create(
            "mcp.execute_tool",
            {"name": "write_file", "args": {"path": "x"}},
            created_by=admin.id,
            created_by_role=admin.role,
        )
        _auth(client, regular_user[1])
        resp = client.post(
            f"/api/mcp/tools/previews/{preview.preview_id}/approve",
            json={"content_hash": preview.content_hash, "confirm": True},
        )
        assert resp.status_code == 403
        assert store.get(preview.preview_id).state == "created"

    def test_n1_mcp_regular_user_cannot_execute_write(
        self, client, regular_user
    ):
        from backend.routers import mcp as mcp_router

        _auth(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "write_file", "mutating": True}]
        )
        inst.execute_tool = AsyncMock(return_value={"ok": True})
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/execute",
                json={
                    "name": "write_file",
                    "args": {"path": "x"},
                    "preview_id": "ignored",
                },
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 403
        inst.execute_tool.assert_not_called()


# ── N1-proposal: no auto-approve ─────────────────────────────────────────────


class TestN1ProposalNoAutoApprove:
    def test_n1_proposal_rejects_unapproved_preview(self, client, admin_user):
        from backend.routers import overlord as overlord_router

        user, token = admin_user
        _auth(client, token)
        store = get_preview_store()
        preview = store.create(
            "overlord.dispatch",
            {
                "task": "merge develop",
                "steps": [],
                "scope": {},
                "estimated_duration": 0,
                "requires_approval": False,
                "active_project": "nebulus-core",
                "token_budget": 50000,
            },
            created_by=user.id,
            created_by_role=user.role,
            metadata={"proposal_id": "prop-1"},
        )
        assert preview.state == "created"
        svc = MagicMock()
        svc.approve_proposal.side_effect = PermissionError(
            "Proposal preview must be approved before proposal execute "
            f"(state={preview.state})"
        )
        app.dependency_overrides[overlord_router._get_service] = lambda: svc
        try:
            # Call real service path via a thin wrapper that uses the store.
            from backend.services.overlord_service import OverlordService

            real = OverlordService.__new__(OverlordService)
            real._proposal_store = MagicMock()
            real._proposal_store.get.return_value = MagicMock(task="merge develop")
            with pytest.raises(PermissionError, match="must be approved"):
                real.approve_proposal(
                    "prop-1",
                    preview.preview_id,
                    actor_id=user.id,
                    actor_role=user.role,
                    content_hash=preview.content_hash,
                )
        finally:
            app.dependency_overrides.pop(overlord_router._get_service, None)
        assert store.get(preview.preview_id).state == "created"


# ── N2: freeze project + budget ──────────────────────────────────────────────


class TestN2FrozenProjectBudget:
    @pytest.mark.asyncio
    async def test_n2_client_project_budget_ignored_at_execute(self, admin_user):
        user, _ = admin_user
        store = get_preview_store()
        preview = store.create(
            "overlord.dispatch",
            {
                "task": "build auth feature for nebulus-core",
                "active_project": "nebulus-core",
                "token_budget": 12000,
            },
            created_by=user.id,
            created_by_role=user.role,
        )
        store.approve(
            preview.preview_id, actor_id=user.id, actor_role=user.role
        )
        router = ConversationRouter()
        request = DispatchRequest(
            user_message="build auth feature for nebulus-core",
            preview_id=preview.preview_id,
            content_hash=preview.content_hash,
            context=DispatchContext(
                active_project="evil-other-project",
                token_budget=999999,
            ),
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

        mock_svc.run_governance_check.assert_called_once_with(
            "build auth feature for nebulus-core", "nebulus-core"
        )
        dispatched = mock_svc.dispatch_from_chat.call_args[0][0]
        assert dispatched.context.active_project == "nebulus-core"
        assert dispatched.context.token_budget == 12000
        assert any(e.type == "result" for e in events)


# ── R4/N3: CLI value validation ──────────────────────────────────────────────


class TestR4CliValueValidation:
    def test_r4_sandbox_false_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--sandbox=false"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--sandbox", "false"]
            )

    def test_r4_available_tools_shell_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--available-tools=shell,read"],
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--available-tools", "read,shell"],
            )

    def test_r4_workdir_root_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--workdir=/"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--workdir", "/"]
            )

    def test_r4_workdir_outside_mount_rejected(self, tmp_path):
        allowed = tmp_path / "proj"
        allowed.mkdir()
        sandbox = SandboxContext(
            sandboxed_worktree=True,
            has_write_credentials=False,
            allowed_mounts=(str(allowed),),
        )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                sandbox=sandbox,
                extra_args=["--workdir", str(tmp_path / "other")],
            )


# ── R5: BaseException not swallowed ──────────────────────────────────────────


class TestR5WatchCleanupExceptions:
    def test_r5_does_not_catch_baseexception(self):
        import inspect

        from backend.routers.admin import _sse_log_events

        src = inspect.getsource(_sse_log_events)
        assert "except BaseException" not in src
        assert "except asyncio.CancelledError" in src
        assert "except Exception" in src

    def test_r5_cancelled_error_still_releases_slot(self):
        """Cleanup runs for CancelledError; BaseException types are not caught."""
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

        class TrackingGen:
            def __iter__(self):
                return self

            def __next__(self):
                return "line"

            def close(self):
                pass

        async def cancel_thread(*_a, **_k):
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
                side_effect=cancel_thread,
            ):
                mgr.stream_logs.return_value = TrackingGen()
                with pytest.raises(asyncio.CancelledError):
                    await agen.__anext__()

        asyncio.run(run())
        assert released["n"] == 1
        assert try_acquire_log_stream_slot()
        release_log_stream_slot()


# ── N5: MCP read path confinement ────────────────────────────────────────────


class TestN5McpReadPathConfinement:
    def test_n5_read_rejects_path_traversal(self, client, regular_user):
        from backend.routers import mcp as mcp_router

        _auth(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "read_file", "read_only": True}]
        )
        inst.execute_tool = AsyncMock(return_value={"ok": True})
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/execute",
                json={
                    "name": "read_file",
                    "args": {"path": "../../.ssh/id_ed25519"},
                },
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 400
        inst.execute_tool.assert_not_called()

    def test_n5_read_rejects_absolute_path(self, client, regular_user):
        from backend.routers import mcp as mcp_router

        _auth(client, regular_user[1])
        inst = MagicMock()
        inst.list_tools = AsyncMock(
            return_value=[{"name": "read_file", "read_only": True}]
        )
        inst.execute_tool = AsyncMock(return_value={"ok": True})
        app.dependency_overrides[mcp_router.get_mcp_client] = lambda: inst
        try:
            resp = client.post(
                "/api/mcp/tools/execute",
                json={
                    "name": "read_file",
                    "args": {"path": "/etc/passwd"},
                },
            )
        finally:
            app.dependency_overrides.pop(mcp_router.get_mcp_client, None)
        assert resp.status_code == 400
        inst.execute_tool.assert_not_called()
