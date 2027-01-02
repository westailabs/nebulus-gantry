"""Tests for admin routes and role-based access control."""
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
from backend.models.collection import Collection  # noqa: E402, F401
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.document import Document  # noqa: E402, F401
from backend.models.document_chunk import DocumentChunk  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.persona import Persona  # noqa: E402, F401
from backend.models.audit_event import AuditEvent  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.chat_service import ChatService  # noqa: E402
from backend.services.document_service import DocumentService  # noqa: E402
from backend.services.runner.task_store import TaskStore  # noqa: E402
from backend.services.preview_store import PreviewNotFound, PreviewStore  # noqa: E402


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
def admin_user(db):
    """Create an admin user and return (user, session_token)."""
    auth = AuthService(db)
    user = auth.create_user(
        email="admin@test.com",
        password="adminpass123",
        display_name="Admin User",
        role="admin",
    )
    token = auth.create_session(user.id)
    return user, token


@pytest.fixture
def regular_user(db):
    """Create a regular user and return (user, session_token)."""
    auth = AuthService(db)
    user = auth.create_user(
        email="user@test.com",
        password="userpass123",
        display_name="Regular User",
        role="user",
    )
    token = auth.create_session(user.id)
    return user, token


# ── Authentication tests ─────────────────────────────────────────────────────


class TestAdminAuthentication:
    """Test that unauthenticated requests are rejected with 401."""

    def test_list_users_unauthenticated(self, client):
        response = client.get("/api/admin/users")
        assert response.status_code == 401

    def test_create_user_unauthenticated(self, client):
        response = client.post("/api/admin/users", json={
            "email": "new@test.com",
            "password": "pass123",
            "display_name": "New User",
        })
        assert response.status_code == 401

    def test_delete_user_unauthenticated(self, client):
        response = client.delete("/api/admin/users/1")
        assert response.status_code == 401

    def test_list_services_unauthenticated(self, client):
        response = client.get("/api/admin/services")
        assert response.status_code == 401

    def test_restart_service_unauthenticated(self, client):
        response = client.post("/api/admin/services/web/restart")
        assert response.status_code == 401

    def test_list_models_unauthenticated(self, client):
        response = client.get("/api/admin/models")
        assert response.status_code == 401

    def test_switch_model_unauthenticated(self, client):
        response = client.post("/api/admin/models/switch", json={"model_id": "gpt-4"})
        assert response.status_code == 401

    def test_stream_logs_unauthenticated(self, client):
        response = client.get("/api/admin/logs/web")
        assert response.status_code == 401


# ── Authorization tests (non-admin rejected with 403) ────────────────────────


class TestAdminAuthorization:
    """Test that non-admin users are rejected with 403."""

    def test_list_users_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": token},
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "Admin access required"

    def test_create_user_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.post(
            "/api/admin/users",
            json={
                "email": "new@test.com",
                "password": "pass123",
                "display_name": "New User",
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_delete_user_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.delete(
            "/api/admin/users/1",
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_list_services_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.get(
            "/api/admin/services",
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_restart_service_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.post(
            "/api/admin/services/web/restart",
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_list_models_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.get(
            "/api/admin/models",
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_switch_model_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.post(
            "/api/admin/models/switch",
            json={"model_id": "gpt-4"},
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_stream_logs_non_admin(self, client, regular_user):
        _, token = regular_user
        response = client.get(
            "/api/admin/logs/web",
            cookies={"session_token": token},
        )
        assert response.status_code == 403


# ── Admin access tests (admin users allowed) ─────────────────────────────────


class TestAdminAccess:
    """Test that admin users can access admin endpoints."""

    def test_list_users_admin(self, client, admin_user):
        _, token = admin_user
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "users" in data
        assert isinstance(data["users"], list)

    def test_list_services_admin(self, client, admin_user):
        _, token = admin_user
        response = client.get(
            "/api/admin/services",
            cookies={"session_token": token},
        )
        # 200 if Docker is configured and mocked; 503 when it is not (the test default).
        assert response.status_code in (200, 503)
        if response.status_code == 200:
            data = response.json()
            assert "services" in data
            assert isinstance(data["services"], list)

    def test_restart_service_admin_responds(self, client, admin_user):
        _, token = admin_user
        response = client.post(
            "/api/admin/services/web/restart",
            cookies={"session_token": token},
        )
        # Depending on Docker availability, allowlist and container existence:
        # 200 = restarted, 403 = not permitted, 404 = not found, 503 = Docker unavailable
        assert response.status_code in (200, 403, 404, 503)

    def test_list_models_admin(self, client, admin_user):
        _, token = admin_user
        response = client.get(
            "/api/admin/models",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "models" in data
        assert isinstance(data["models"], list)

    def test_switch_model_admin_tabby_unavailable(self, client, admin_user):
        """POST /admin/models/switch returns 503 when TabbyAPI is unreachable."""
        _, token = admin_user
        response = client.post(
            "/api/admin/models/switch",
            json={"model_id": "gpt-4"},
            cookies={"session_token": token},
        )
        # TabbyAPI not running in test environment -> 503
        assert response.status_code == 503

    def test_stream_logs_admin(self, client, admin_user):
        _, token = admin_user
        with patch("backend.routers.admin._service_manager") as mock_ds:
            mock_ds.available = True

            def fake_stream(name, tail=100, **_kwargs):
                yield "test log line"

            mock_ds.stream_logs = fake_stream

            response = client.get(
                "/api/admin/logs/web",
                cookies={"session_token": token},
            )
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]

    def test_stream_logs_returns_sse_data(self, client, admin_user):
        """GET /admin/logs/{name} streams SSE-formatted log lines."""
        _, token = admin_user
        with patch("backend.routers.admin._service_manager") as mock_ds:
            mock_ds.available = True

            def fake_stream(name, tail=100, **_kwargs):
                yield "2026-02-03 INFO Starting server"
                yield "2026-02-03 INFO Ready"

            mock_ds.stream_logs = fake_stream

            response = client.get(
                "/api/admin/logs/gantry-api",
                cookies={"session_token": token},
            )
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            body = response.text
            assert "data: " in body
            assert "Starting server" in body

    def test_stream_logs_docker_unavailable(self, client, admin_user):
        """GET /admin/logs/{name} returns 503 when Docker is unavailable."""
        _, token = admin_user
        with patch("backend.routers.admin._service_manager") as mock_ds:
            mock_ds.available = False

            response = client.get(
                "/api/admin/logs/gantry-api",
                cookies={"session_token": token},
            )
            assert response.status_code == 503

    def test_stream_logs_cap_returns_503(self, client, admin_user):
        """GET /admin/logs/{name} returns 503 when the concurrent stream cap is hit."""
        _, token = admin_user
        with patch("backend.routers.admin._service_manager") as mock_ds:
            mock_ds.available = True
            with patch(
                "backend.routers.admin.try_acquire_log_stream_slot",
                return_value=False,
            ):
                response = client.get(
                    "/api/admin/logs/gantry-api",
                    cookies={"session_token": token},
                )
            assert response.status_code == 503
            assert "Too many log streams" in response.json()["detail"]
            mock_ds.stream_logs.assert_not_called()

    def test_stream_slot_released_when_response_start_fails(self):
        """S2: slot must free even if the body generator never runs."""
        import asyncio

        from backend.routers.admin import (
            GuardedStreamingResponse,
            make_one_shot_releaser,
        )
        from backend.services.docker_service import (
            release_log_stream_slot,
            try_acquire_log_stream_slot,
        )

        assert try_acquire_log_stream_slot()
        release_once = make_one_shot_releaser(release_log_stream_slot)

        def body():
            yield "data: never\n\n"

        response = GuardedStreamingResponse(
            body(),
            media_type="text/event-stream",
            on_done=release_once,
        )

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                raise RuntimeError("client gone before body")

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}}

        async def run():
            with pytest.raises(RuntimeError, match="client gone"):
                await response(scope, receive, send)

        asyncio.run(run())

        # Slot is free again.
        assert try_acquire_log_stream_slot()
        release_log_stream_slot()

        # One-shot: a second release must not raise ValueError on BoundedSemaphore.
        release_once()
        release_once()

    def test_stream_logs_stops_promptly_on_disconnect(self, client, admin_user):
        """S3: client disconnect must end the stream well before the 60s deadline."""
        import threading
        import time

        _, token = admin_user
        started = threading.Event()
        stop_seen = threading.Event()

        def fake_stream(name, tail=100, **kwargs):
            stop_event = kwargs.get("stop_event")
            started.set()
            deadline = time.monotonic() + 60
            try:
                while time.monotonic() < deadline:
                    if stop_event is not None and stop_event.is_set():
                        return
                    time.sleep(0.05)
                    yield "idle-line"
            finally:
                if stop_event is not None and stop_event.is_set():
                    stop_seen.set()

        with patch("backend.routers.admin._service_manager") as mock_ds:
            mock_ds.available = True
            mock_ds.stream_logs = fake_stream

            disconnect_after = {"n": 0}

            async def is_disconnected(_self=None):
                disconnect_after["n"] += 1
                return disconnect_after["n"] > 1

            with patch(
                "starlette.requests.Request.is_disconnected",
                new=is_disconnected,
            ):
                t0 = time.monotonic()
                response = client.get(
                    "/api/admin/logs/gantry-api",
                    cookies={"session_token": token},
                )
                elapsed = time.monotonic() - t0

        assert response.status_code == 200
        assert started.is_set()
        assert stop_seen.wait(timeout=2.0), "stop_event was never set on disconnect"
        assert elapsed < 5.0, f"disconnect took too long: {elapsed:.2f}s"


# ── Gantry-only container access (Docker client fully mocked) ───────────────


def _manager_with_containers(*containers, allowed_containers=None):
    """Real ServiceManager over a mocked Docker client; no daemon is contacted."""
    from unittest.mock import MagicMock

    from backend.services.service_manager import ServiceManager

    by_name = {c.name: c for c in containers}
    client = MagicMock()

    def _get(name):
        if name not in by_name:
            from docker.errors import NotFound

            raise NotFound("no such container")
        return by_name[name]

    client.containers.get.side_effect = _get
    client.containers.list.return_value = list(containers)
    names = list(allowed_containers) if allowed_containers is not None else [c.name for c in containers]
    with (
        patch("backend.services.docker_service.create_docker_client", return_value=client),
        patch("backend.services.service_manager._load_adapter", return_value=None),
        patch("backend.services.docker_service.settings.docker_allowed_containers", names),
        patch("backend.services.docker_service.settings.docker_allowed_projects", []),
    ):
        return ServiceManager(), client


def _container(name, project="nebulus-gantry"):
    from unittest.mock import MagicMock

    c = MagicMock()
    c.name = name
    c.status = "running"
    c.short_id = "abc123"
    c.labels = {"com.docker.compose.project": project}
    return c


class TestAdminContainerAllowlist:
    """Restart and log routes only reach Gantry's own containers."""

    def test_restart_allowed_container(self, client, admin_user):
        _, token = admin_user
        own = _container("nebulus-gantry-backend-1")
        manager, _ = _manager_with_containers(own)
        with patch("backend.routers.admin._service_manager", manager):
            response = client.post(
                "/api/admin/services/nebulus-gantry-backend-1/restart",
                cookies={"session_token": token},
            )
        assert response.status_code == 200
        own.restart.assert_called_once()

    @pytest.mark.parametrize("name", ["shared-neo4j", "shared-rag"])
    def test_restart_shared_container_is_403(self, client, admin_user, name):
        _, token = admin_user
        shared = _container(name)
        manager, mock_client = _manager_with_containers(shared)
        with patch("backend.routers.admin._service_manager", manager):
            response = client.post(
                f"/api/admin/services/{name}/restart",
                cookies={"session_token": token},
            )
        assert response.status_code == 403
        shared.restart.assert_not_called()
        mock_client.containers.get.assert_not_called()

    def test_restart_unknown_container_is_403(self, client, admin_user):
        _, token = admin_user
        other = _container("postgres-db", project="other")
        manager, _ = _manager_with_containers(other, allowed_containers=[])
        with patch("backend.routers.admin._service_manager", manager):
            response = client.post(
                "/api/admin/services/postgres-db/restart",
                cookies={"session_token": token},
            )
        assert response.status_code == 403
        other.restart.assert_not_called()

    @pytest.mark.parametrize("name", ["shared-neo4j", "shared-rag"])
    def test_logs_shared_container_is_403(self, client, admin_user, name):
        _, token = admin_user
        shared = _container(name)
        manager, _ = _manager_with_containers(shared)
        with patch("backend.routers.admin._service_manager", manager):
            response = client.get(
                f"/api/admin/logs/{name}", cookies={"session_token": token}
            )
        assert response.status_code == 403
        shared.logs.assert_not_called()

    def test_logs_unknown_container_is_403(self, client, admin_user):
        _, token = admin_user
        other = _container("postgres-db", project="other")
        manager, _ = _manager_with_containers(other, allowed_containers=[])
        with patch("backend.routers.admin._service_manager", manager):
            response = client.get(
                "/api/admin/logs/postgres-db", cookies={"session_token": token}
            )
        assert response.status_code == 403
        other.logs.assert_not_called()

    def test_logs_allowed_container_streams(self, client, admin_user):
        _, token = admin_user
        own = _container("nebulus-gantry-backend-1")
        own.logs.return_value = [b"hello\n"]
        manager, _ = _manager_with_containers(own)
        with patch("backend.routers.admin._service_manager", manager):
            response = client.get(
                "/api/admin/logs/nebulus-gantry-backend-1",
                cookies={"session_token": token},
            )
        assert response.status_code == 200
        assert "hello" in response.text

    def test_services_list_hides_shared_containers(self, client, admin_user):
        _, token = admin_user
        manager, _ = _manager_with_containers(
            _container("nebulus-gantry-backend-1"), _container("shared-neo4j")
        )
        with patch("backend.routers.admin._service_manager", manager):
            response = client.get(
                "/api/admin/services", cookies={"session_token": token}
            )
        assert response.status_code == 200
        names = [s["name"] for s in response.json()["services"]]
        assert names == ["nebulus-gantry-backend-1"]

    def test_inspect_error_is_503(self, client, admin_user):
        _, token = admin_user
        own = _container("nebulus-gantry-backend-1")
        manager, mock_client = _manager_with_containers(own)
        mock_client.containers.get.side_effect = Exception("daemon error")
        with patch("backend.routers.admin._service_manager", manager):
            response = client.post(
                "/api/admin/services/nebulus-gantry-backend-1/restart",
                cookies={"session_token": token},
            )
        assert response.status_code == 503
        own.restart.assert_not_called()

    def _manager_with_adapter_only(self):
        """ServiceManager with a present adapter and Docker not configured."""
        from backend.services.docker_service import DockerNotConfigured
        from backend.services.service_manager import ServiceManager

        adapter = MagicMock()
        adapter.services = [{"name": "all", "status": "online", "id": "pm2-1"}]
        adapter.restart_services.return_value = True
        adapter.get_logs = MagicMock()
        with patch(
            "backend.services.docker_service.create_docker_client",
            side_effect=DockerNotConfigured("set GANTRY_DOCKER_HOST"),
        ), patch("backend.services.service_manager._load_adapter", return_value=adapter):
            manager = ServiceManager()
        return manager, adapter

    @pytest.mark.parametrize("name", ["all", "neo4j", "unknown-service"])
    def test_restart_skips_adapter_when_docker_unconfigured(
        self, client, admin_user, name
    ):
        _, token = admin_user
        manager, adapter = self._manager_with_adapter_only()
        assert manager.available is False
        with patch("backend.routers.admin._service_manager", manager):
            response = client.post(
                f"/api/admin/services/{name}/restart",
                cookies={"session_token": token},
            )
        assert response.status_code in (403, 503)
        adapter.restart_services.assert_not_called()
        adapter.get_logs.assert_not_called()

    @pytest.mark.parametrize("name", ["all", "neo4j", "unknown-service"])
    def test_logs_skip_adapter_when_docker_unconfigured(
        self, client, admin_user, name
    ):
        _, token = admin_user
        manager, adapter = self._manager_with_adapter_only()
        with patch("backend.routers.admin._service_manager", manager):
            response = client.get(
                f"/api/admin/logs/{name}", cookies={"session_token": token}
            )
        assert response.status_code in (403, 503)
        adapter.restart_services.assert_not_called()
        adapter.get_logs.assert_not_called()

    def test_list_skips_adapter_when_docker_unconfigured(self, client, admin_user):
        _, token = admin_user
        manager, adapter = self._manager_with_adapter_only()
        with patch("backend.routers.admin._service_manager", manager):
            response = client.get(
                "/api/admin/services", cookies={"session_token": token}
            )
        assert response.status_code == 503
        adapter.restart_services.assert_not_called()
        adapter.get_logs.assert_not_called()

    def test_docker_not_configured_is_503_with_reason(self, client, admin_user):
        from backend.services.docker_service import DockerNotConfigured
        from backend.services.service_manager import ServiceManager

        _, token = admin_user
        with patch(
            "backend.services.docker_service.create_docker_client",
            side_effect=DockerNotConfigured("set GANTRY_DOCKER_HOST"),
        ), patch("backend.services.service_manager._load_adapter", return_value=None):
            manager = ServiceManager()
        with patch("backend.routers.admin._service_manager", manager):
            response = client.post(
                "/api/admin/services/nebulus-gantry-backend-1/restart",
                cookies={"session_token": token},
            )
        assert response.status_code == 503
        assert "GANTRY_DOCKER_HOST" in response.json()["detail"]


# ── Invalid session tests ────────────────────────────────────────────────────


class TestInvalidSession:
    """Test that invalid/expired session tokens are rejected."""

    def test_invalid_token(self, client):
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": "invalid-token-value"},
        )
        assert response.status_code == 401

    def test_empty_token(self, client):
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": ""},
        )
        assert response.status_code == 401


# ── User Management CRUD tests ───────────────────────────────────────────────


class TestUserManagementCRUD:
    """Test the user management API (Task 24)."""

    def test_list_users_returns_existing(self, client, admin_user, regular_user):
        """GET /admin/users should return all users in the database."""
        _, token = admin_user
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        users = data["users"]
        assert len(users) == 2
        emails = {u["email"] for u in users}
        assert "admin@test.com" in emails
        assert "user@test.com" in emails
        # Ensure password hashes are NOT exposed
        for u in users:
            assert "password_hash" not in u
            assert "password" not in u

    def test_list_users_contains_expected_fields(self, client, admin_user):
        """Each user object should have id, email, display_name, role."""
        _, token = admin_user
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        users = response.json()["users"]
        assert len(users) >= 1
        user = users[0]
        assert "id" in user
        assert "email" in user
        assert "display_name" in user
        assert "role" in user

    def test_create_user_success(self, client, admin_user):
        """POST /admin/users should create a new user and return 201."""
        _, token = admin_user
        response = client.post(
            "/api/admin/users",
            json={
                "email": "new@test.com",
                "password": "newpass123",
                "display_name": "New User",
                "role": "user",
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["email"] == "new@test.com"
        assert data["display_name"] == "New User"
        assert data["role"] == "user"
        assert "id" in data
        assert "password_hash" not in data
        assert "password" not in data

    def test_create_user_default_role(self, client, admin_user):
        """Creating a user without specifying role should default to 'user'."""
        _, token = admin_user
        response = client.post(
            "/api/admin/users",
            json={
                "email": "default@test.com",
                "password": "pass123",
                "display_name": "Default Role User",
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 201
        assert response.json()["role"] == "user"

    def test_create_user_admin_role(self, client, admin_user):
        """Creating a user with admin role should succeed."""
        _, token = admin_user
        response = client.post(
            "/api/admin/users",
            json={
                "email": "admin2@test.com",
                "password": "adminpass",
                "display_name": "Another Admin",
                "role": "admin",
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 201
        assert response.json()["role"] == "admin"

    def test_create_user_duplicate_email_409(self, client, admin_user):
        """POST /admin/users with an existing email should return 409."""
        _, token = admin_user
        # admin@test.com already exists from admin_user fixture
        response = client.post(
            "/api/admin/users",
            json={
                "email": "admin@test.com",
                "password": "anotherpass",
                "display_name": "Duplicate",
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 409
        assert "already exists" in response.json()["detail"].lower()

    def test_create_user_shows_in_list(self, client, admin_user):
        """A newly created user should appear in GET /admin/users."""
        _, token = admin_user
        # Create user
        client.post(
            "/api/admin/users",
            json={
                "email": "listed@test.com",
                "password": "pass123",
                "display_name": "Listed User",
            },
            cookies={"session_token": token},
        )
        # Verify appears in list
        response = client.get(
            "/api/admin/users",
            cookies={"session_token": token},
        )
        emails = {u["email"] for u in response.json()["users"]}
        assert "listed@test.com" in emails

    def test_delete_user_success(self, client, admin_user, regular_user):
        """DELETE /admin/users/:id should remove the user."""
        user_obj, _ = regular_user
        _, admin_token = admin_user
        response = client.delete(
            f"/api/admin/users/{user_obj.id}",
            cookies={"session_token": admin_token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "deleted" in data["message"].lower()
        # Verify user no longer in list
        list_resp = client.get(
            "/api/admin/users",
            cookies={"session_token": admin_token},
        )
        emails = {u["email"] for u in list_resp.json()["users"]}
        assert "user@test.com" not in emails

    def test_delete_user_with_conversations(self, client, db, admin_user, regular_user):
        """Deleting a user who has conversations must succeed and remove those rows."""
        user_obj, _ = regular_user
        user_id = user_obj.id
        _, admin_token = admin_user
        chat = ChatService(db)
        conv = chat.create_conversation(user_id, title="Owned thread")
        chat.add_message(
            conv.id,
            "user",
            "keep until user delete",
            user_id=user_id,
            created_at=conv.created_at,
        )
        conv_id = conv.id
        response = client.delete(
            f"/api/admin/users/{user_id}",
            cookies={"session_token": admin_token},
        )
        assert response.status_code == 200
        db.expire_all()
        assert db.query(User).filter(User.id == user_id).first() is None
        assert db.query(Conversation).filter(Conversation.id == conv_id).first() is None
        assert (
            db.query(Message).filter(Message.conversation_id == conv_id).count() == 0
        )

    def test_delete_user_removes_only_their_documents_and_collections(
        self, client, db, admin_user, regular_user
    ):
        user_obj, _ = regular_user
        other = User(
            email="other-docs@test.com",
            password_hash="x",
            display_name="Other User",
            role="user",
        )
        db.add(other)
        db.commit()
        target_collection = Collection(user_id=user_obj.id, name="Target")
        other_collection = Collection(user_id=other.id, name="Other")
        db.add_all([target_collection, other_collection])
        db.commit()
        target_document = Document(
            user_id=user_obj.id,
            collection_id=target_collection.id,
            filename="target.txt",
            content_type="text/plain",
            file_size=1,
        )
        other_document = Document(
            user_id=other.id,
            collection_id=other_collection.id,
            filename="other.txt",
            content_type="text/plain",
            file_size=1,
        )
        db.add_all([target_document, other_document])
        db.commit()
        target_document_id = target_document.id
        target_collection_id = target_collection.id
        other_document_id = other_document.id
        other_collection_id = other_collection.id
        _, admin_token = admin_user

        response = client.delete(
            f"/api/admin/users/{user_obj.id}",
            cookies={"session_token": admin_token},
        )

        assert response.status_code == 200
        db.expire_all()
        assert db.query(Document).filter_by(id=target_document_id).first() is None
        assert db.query(Collection).filter_by(id=target_collection_id).first() is None
        assert db.query(Document).filter_by(id=other_document_id).first() is not None
        assert db.query(Collection).filter_by(id=other_collection_id).first() is not None

    def test_delete_user_removes_persona_chroma_and_audits_counts(
        self, client, db, admin_user, regular_user
    ):
        user, _ = regular_user
        user_id = user.id
        admin, token = admin_user
        persona = Persona(user_id=user_id, name="Private", system_prompt="private prompt")
        db.add(persona)
        db.commit()
        persona_id = persona.id
        conversation = ChatService(db).create_conversation(user_id)
        conversation_id = conversation.id
        ChatService(db).add_message(
            conversation_id, "user", "private text",
            user_id=user_id, created_at=conversation.created_at,
        )
        collection = Collection(user_id=user_id, name="private")
        db.add(collection)
        db.flush()
        db.add(Document(
            user_id=user_id, collection_id=collection.id, filename="private.txt",
            content_type="text/plain", file_size=1,
        ))
        db.commit()
        chroma = MagicMock()
        doc_collection = MagicMock()
        doc_collection.metadata = {}
        messages_collection = MagicMock()
        messages_collection.metadata = {}
        chroma.list_collections.return_value = [
            SimpleNamespace(name=f"user_{user_id}_documents"),
            SimpleNamespace(name=f"user_{user_id}_messages"),
        ]
        chroma.get_collection.side_effect = [doc_collection, messages_collection]
        with patch("backend.routers.admin.get_chroma_client", return_value=chroma):
            response = client.delete(
                f"/api/admin/users/{user_id}", cookies={"session_token": token}
            )
        assert response.status_code == 200
        chroma.delete_collection.assert_not_called()
        assert doc_collection.modify.call_args.kwargs["name"].startswith(
            f"quarantine_{user_id}_documents_"
        )
        assert messages_collection.modify.call_args.kwargs["name"].startswith(
            f"quarantine_{user_id}_messages_"
        )
        db.expire_all()
        assert db.query(Persona).filter_by(id=persona_id).first() is None
        listing = client.get("/api/personas", cookies={"session_token": token})
        assert listing.status_code == 200
        assert persona_id not in [item["id"] for item in listing.json()]
        assert client.get(
            f"/api/personas/{persona_id}", cookies={"session_token": token}
        ).status_code == 404
        audit = db.query(AuditEvent).filter_by(
            action="user.delete", resource_id=user_id, user_id=admin.id
        ).one()
        assert json.loads(audit.detail) == {
            "conversation_ids": [conversation_id],
            "conversations": 1,
            "messages": 1,
            "documents": 1,
            "collections": 1,
            "personas": 1,
            "role": "user",
        }

    def test_delete_user_logs_chroma_failure_without_exception_text(
        self, client, admin_user, regular_user, caplog
    ):
        user, _ = regular_user
        user_id = user.id
        _, token = admin_user
        chroma = MagicMock()
        collection = MagicMock()
        collection.metadata = {}
        collection.modify.side_effect = RuntimeError("private document text")
        chroma.list_collections.return_value = [
            SimpleNamespace(name=f"user_{user_id}_documents")
        ]
        chroma.get_collection.return_value = collection
        with patch("backend.routers.admin.get_chroma_client", return_value=chroma):
            response = client.delete(
                f"/api/admin/users/{user_id}", cookies={"session_token": token}
            )
        assert response.status_code == 200
        assert f"ChromaDB cleanup failed for user_id={user_id} collection=documents" in caplog.text
        assert "private document text" not in caplog.text

    def test_deleted_highest_user_id_is_not_reused_after_vector_cleanup_failure(
        self, client, db, admin_user, regular_user
    ):
        user, _ = regular_user
        old_id = user.id
        _, token = admin_user
        stale_document = Document(
            user_id=old_id,
            filename="old.txt",
            content_type="text/plain",
            file_size=1,
            status="ready",
        )
        db.add(stale_document)
        db.commit()
        db.refresh(stale_document)
        old_doc_id = stale_document.id
        chroma = MagicMock()
        collection = MagicMock()
        collection.metadata = {}
        collection.modify.side_effect = RuntimeError("cleanup failure")
        chroma.list_collections.return_value = [
            SimpleNamespace(name=f"user_{old_id}_documents")
        ]
        chroma.get_collection.return_value = collection
        with patch("backend.routers.admin.get_chroma_client", return_value=chroma):
            deleted = client.delete(
                f"/api/admin/users/{old_id}", cookies={"session_token": token}
            )
        assert deleted.status_code == 200

        created = client.post(
            "/api/admin/users",
            json={
                "email": "replacement@test.com",
                "password": "replacement-password",
                "display_name": "Replacement",
            },
            cookies={"session_token": token},
        )
        assert created.status_code == 201
        replacement_id = created.json()["id"]
        assert replacement_id > old_id

        vector = MagicMock()
        vector.search.return_value = {
            "documents": [["old account private text"]],
            "distances": [[0.1]],
            "metadatas": [[{
                "document_id": old_doc_id,
                "filename": "old.txt",
                "chunk_index": 0,
                "user_id": old_id,
                "document_created_at": stale_document.created_at.isoformat(),
            }]],
        }
        with patch("backend.services.document_service.get_vector_client", return_value=vector):
            assert DocumentService(db).search_documents(replacement_id, "old") == []
        assert vector.search.call_args.args[0] == f"user_{replacement_id}_documents"

        import asyncio
        from backend.services.memory_service import MemoryService

        memory_vector = MagicMock()
        memory_vector.search.side_effect = lambda name, query, n_results: {
            "documents": [["old account memory"]] if name == f"user_{old_id}_messages"
            else [[]],
            "distances": [[0.1]] if name == f"user_{old_id}_messages" else [[]],
            "metadatas": [[{}]] if name == f"user_{old_id}_messages" else [[]],
        }
        with patch(
            "backend.services.memory_service.get_vector_client",
            return_value=memory_vector,
        ):
            memory = MemoryService(replacement_id)
            assert asyncio.run(memory.search_similar("old")) == []
        assert memory_vector.search.call_args.args[0] == f"user_{replacement_id}_messages"

    def test_delete_user_invalidates_pending_work_and_removes_graph(
        self, client, admin_user, regular_user, tmp_path, monkeypatch
    ):
        from backend.routers import admin as admin_router

        user, _ = regular_user
        user_id = user.id
        _, token = admin_user
        tasks = TaskStore()
        pending = tasks.create("pending prompt", user_id)
        completed = tasks.create("done", user_id)
        tasks.update(completed.id, status="applied")
        another_user_task = tasks.create("other user's task", user_id + 100)
        previews = PreviewStore()
        pending_preview = previews.create(
            "runner.plan_apply", {"prompt": "private"}, created_by=user_id
        )
        other_preview = previews.create(
            "runner.plan_apply", {"prompt": "other"}, created_by=user_id + 100
        )
        runner = SimpleNamespace(tasks=tasks, previews=previews)
        graph = tmp_path / f"user_{user_id}_graph.json"
        graph.write_text('{"private":"graph"}')
        monkeypatch.setattr(admin_router, "DATA_DIR", tmp_path)

        with patch("backend.routers.admin.get_runner_service", return_value=runner):
            response = client.delete(
                f"/api/admin/users/{user_id}", cookies={"session_token": token}
            )

        assert response.status_code == 200
        assert tasks.get(pending.id).status == "failed"
        assert tasks.get(pending.id).preview_id is None
        assert tasks.get(completed.id).status == "applied"
        assert tasks.get(another_user_task.id).status == "created"
        with pytest.raises(PreviewNotFound):
            previews.get(pending_preview.preview_id)
        assert previews.get(other_preview.preview_id) is other_preview
        assert not graph.exists()

    def test_delete_user_not_found_404(self, client, admin_user):
        """DELETE /admin/users/:id with non-existent id returns 404."""
        _, token = admin_user
        response = client.delete(
            "/api/admin/users/99999",
            cookies={"session_token": token},
        )
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_delete_self_rejected(self, client, admin_user):
        """Admin cannot delete themselves."""
        user_obj, token = admin_user
        response = client.delete(
            f"/api/admin/users/{user_obj.id}",
            cookies={"session_token": token},
        )
        assert response.status_code == 400
        assert "yourself" in response.json()["detail"].lower()

    def test_update_user_display_name(self, client, admin_user, regular_user):
        """PATCH /admin/users/:id updates display name."""
        _, token = admin_user
        reg_user, _ = regular_user
        response = client.patch(
            f"/api/admin/users/{reg_user.id}",
            json={"display_name": "New Name"},
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        assert response.json()["display_name"] == "New Name"

    def test_update_user_role(self, client, admin_user, regular_user):
        """PATCH /admin/users/:id updates role."""
        _, token = admin_user
        reg_user, _ = regular_user
        response = client.patch(
            f"/api/admin/users/{reg_user.id}",
            json={"role": "admin"},
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        assert response.json()["role"] == "admin"

    def test_update_user_password(self, client, admin_user, regular_user):
        """PATCH /admin/users/:id resets password."""
        _, token = admin_user
        reg_user, _ = regular_user
        response = client.patch(
            f"/api/admin/users/{reg_user.id}",
            json={"password": "newpassword123"},
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        # Verify the user can login with the new password
        login_resp = client.post(
            "/api/auth/login",
            json={"email": reg_user.email, "password": "newpassword123"},
        )
        assert login_resp.status_code == 200

    def test_update_user_not_found(self, client, admin_user):
        """PATCH /admin/users/:id with non-existent id returns 404."""
        _, token = admin_user
        response = client.patch(
            "/api/admin/users/99999",
            json={"display_name": "Ghost"},
            cookies={"session_token": token},
        )
        assert response.status_code == 404


# ── Model Unload tests ──────────────────────────────────────────────────────


class TestModelUnload:
    """Test the admin model unload endpoint."""

    def test_unload_model_unauthenticated(self, client):
        """POST /admin/models/unload should require authentication."""
        response = client.post("/api/admin/models/unload")
        assert response.status_code == 401

    def test_unload_model_non_admin(self, client, regular_user):
        """POST /admin/models/unload should require admin role."""
        _, token = regular_user
        response = client.post(
            "/api/admin/models/unload",
            cookies={"session_token": token},
        )
        assert response.status_code == 403

    def test_unload_model_tabby_unavailable(self, client, admin_user):
        """POST /admin/models/unload returns 503 when TabbyAPI is unreachable."""
        _, token = admin_user
        with patch("backend.routers.admin._model_service") as mock_svc:
            from unittest.mock import AsyncMock

            mock_svc.unload_model = AsyncMock(return_value=False)
            response = client.post(
                "/api/admin/models/unload",
                cookies={"session_token": token},
            )
        assert response.status_code == 503

    def test_unload_model_success(self, client, admin_user):
        """POST /admin/models/unload returns 200 when unload succeeds."""
        _, token = admin_user
        with patch("backend.routers.admin._model_service") as mock_svc:
            from unittest.mock import AsyncMock
            mock_svc.unload_model = AsyncMock(return_value=True)
            response = client.post(
                "/api/admin/models/unload",
                cookies={"session_token": token},
            )
        assert response.status_code == 200
        assert "unloaded" in response.json()["message"].lower()


# ── Non-admin Model Routes tests ────────────────────────────────────────────


class TestModelRoutes:
    """Test the non-admin model routes (/api/models)."""

    def test_list_models_unauthenticated(self, client):
        """GET /api/models should require authentication."""
        response = client.get("/api/models")
        assert response.status_code == 401

    def test_list_models_authenticated(self, client, regular_user):
        """GET /api/models should work for any authenticated user."""
        _, token = regular_user
        response = client.get(
            "/api/models",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "models" in data
        assert isinstance(data["models"], list)

    def test_get_active_model_unauthenticated(self, client):
        """GET /api/models/active should require authentication."""
        response = client.get("/api/models/active")
        assert response.status_code == 401

    def test_get_active_model_authenticated(self, client, regular_user):
        """GET /api/models/active should work for any authenticated user."""
        _, token = regular_user
        response = client.get(
            "/api/models/active",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert "model" in data


class TestAdminResetClearsLoginLockout:
    def test_password_reset_clears_lockout(self, client, db, admin_user):
        from backend.config import settings

        target = AuthService(db).create_user(
            email="locked@test.com", password="oldpass123", display_name="Locked", role="user"
        )
        for _ in range(settings.login_max_attempts):
            r = client.post("/api/auth/login", json={"email": "locked@test.com", "password": "bad"})
            assert r.status_code == 401
        blocked = client.post("/api/auth/login", json={"email": "locked@test.com", "password": "newpass456"})
        assert blocked.status_code == 429

        _, token = admin_user
        r = client.patch(
            f"/api/admin/users/{target.id}",
            json={"password": "newpass456"},
            cookies={"session_token": token},
        )
        assert r.status_code == 200
        ok = client.post("/api/auth/login", json={"email": "locked@test.com", "password": "newpass456"})
        assert ok.status_code == 200


class TestVectorCleanupSafety:
    def test_failed_delete_commit_never_quarantines(self, client, db, admin_user, regular_user):
        from sqlalchemy.orm import Session as SQLSession

        user, _ = regular_user
        user_id = user.id
        _, token = admin_user
        chroma = MagicMock()
        with patch("backend.routers.admin.get_chroma_client", return_value=chroma):
            with patch.object(SQLSession, "commit", side_effect=RuntimeError("commit failed")):
                with pytest.raises(RuntimeError, match="commit failed"):
                    client.delete(
                        f"/api/admin/users/{user_id}", cookies={"session_token": token}
                    )
        chroma.list_collections.assert_not_called()
        db.expire_all()
        assert db.query(User).filter_by(id=user_id).one()

    def test_failed_cleanup_is_retained_and_skips_live_user(self, db, regular_user):
        from backend.models.pending_vector_cleanup import PendingVectorCleanup
        from backend.services.vector_quarantine import retry_vector_cleanups

        user, _ = regular_user
        name = f"user_{user.id}_documents"
        db.add(PendingVectorCleanup(collection_name=name, user_id=user.id))
        db.commit()
        chroma = MagicMock()
        retry_vector_cleanups(db.get_bind(), chroma)
        chroma.list_collections.assert_not_called()
        db.expire_all()
        assert db.get(PendingVectorCleanup, name) is not None
