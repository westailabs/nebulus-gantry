"""Tests for auth routes (login, logout, /me)."""
import os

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
from backend.services.auth_service import AuthService  # noqa: E402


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


# ── Login tests ──────────────────────────────────────────────────────────────


class TestLogin:
    """Test POST /api/auth/login."""

    def test_login_success(self, client, test_user):
        """POST /api/auth/login with correct credentials returns 200 and sets cookie."""
        response = client.post(
            "/api/auth/login",
            json={"email": "user@test.com", "password": "correctpass"},
        )
        assert response.status_code == 200
        assert response.json()["message"] == "Login successful"
        assert "session_token" in response.cookies

    def test_login_wrong_password(self, client, test_user):
        """POST /api/auth/login with wrong password returns 401."""
        response = client.post(
            "/api/auth/login",
            json={"email": "user@test.com", "password": "wrongpass"},
        )
        assert response.status_code == 401
        assert response.json()["detail"] == "Invalid credentials"

    def test_login_unknown_email(self, client):
        """POST /api/auth/login with unknown email returns 401."""
        response = client.post(
            "/api/auth/login",
            json={"email": "nobody@test.com", "password": "whatever"},
        )
        assert response.status_code == 401

    def test_login_missing_fields(self, client):
        """POST /api/auth/login with empty JSON body returns 422."""
        response = client.post("/api/auth/login", json={})
        assert response.status_code == 422


# ── Logout tests ─────────────────────────────────────────────────────────────


class TestLogout:
    """Test POST /api/auth/logout."""

    def test_logout_clears_cookie(self, client, test_user):
        """POST /api/auth/logout with session cookie returns 200."""
        _, token = test_user
        response = client.post(
            "/api/auth/logout",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        assert response.json()["message"] == "Logout successful"

    def test_logout_without_cookie(self, client):
        """POST /api/auth/logout without a session cookie still returns 200."""
        response = client.post("/api/auth/logout")
        assert response.status_code == 200
        assert response.json()["message"] == "Logout successful"


# ── Get Me tests ─────────────────────────────────────────────────────────────


class TestGetMe:
    """Test GET /api/auth/me."""

    def test_me_returns_user(self, client, test_user):
        """GET /api/auth/me with valid cookie returns user data without password_hash."""
        user_obj, token = test_user
        response = client.get(
            "/api/auth/me",
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "user@test.com"
        assert data["display_name"] == "Test User"
        assert data["role"] == "user"
        assert "password_hash" not in data
        assert "password" not in data

    def test_me_unauthenticated(self, client):
        """GET /api/auth/me without a cookie returns 401."""
        response = client.get("/api/auth/me")
        assert response.status_code == 401

    def test_me_invalid_token(self, client):
        """GET /api/auth/me with an invalid token cookie returns 401."""
        response = client.get(
            "/api/auth/me",
            cookies={"session_token": "invalid-token-value"},
        )
        assert response.status_code == 401


# ── Change Password tests ──────────────────────────────────────────────────


class TestChangePassword:
    """Test POST /api/auth/change-password."""

    def test_change_password_success(self, client, test_user):
        """Change password with correct current password succeeds."""
        _, token = test_user
        response = client.post(
            "/api/auth/change-password",
            json={"current_password": "correctpass", "new_password": "newpass123"},
            cookies={"session_token": token},
        )
        assert response.status_code == 200
        assert "successfully" in response.json()["message"].lower()
        # Verify login works with new password
        login_resp = client.post(
            "/api/auth/login",
            json={"email": "user@test.com", "password": "newpass123"},
        )
        assert login_resp.status_code == 200

    def test_change_password_wrong_current(self, client, test_user):
        """Change password with wrong current password returns 400."""
        _, token = test_user
        response = client.post(
            "/api/auth/change-password",
            json={"current_password": "wrongpass", "new_password": "newpass123"},
            cookies={"session_token": token},
        )
        assert response.status_code == 400
        assert "incorrect" in response.json()["detail"].lower()

    def test_change_password_unauthenticated(self, client):
        """Change password without a session cookie returns 401."""
        response = client.post(
            "/api/auth/change-password",
            json={"current_password": "old", "new_password": "new"},
        )
        assert response.status_code == 401


# ── Login rate limiting tests ────────────────────────────────────────────────


def _login(client, email="user@test.com", password="wrongpass"):
    return client.post("/api/auth/login", json={"email": email, "password": password})


class TestLoginRateLimit:
    """Failed logins are throttled per email and per client IP."""

    def test_lockout_after_max_failures(self, client, test_user):
        """Five failures return 401 each; the sixth attempt is 429 with Retry-After."""
        from backend.config import settings

        for _ in range(settings.login_max_attempts):
            assert _login(client).status_code == 401
        blocked = _login(client)
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) > 0

    def test_correct_password_blocked_during_lockout(self, client, test_user):
        """A lockout also refuses the correct password (no oracle for guessers)."""
        from backend.config import settings

        for _ in range(settings.login_max_attempts):
            _login(client)
        assert _login(client, password="correctpass").status_code == 429

    def test_unknown_email_is_limited_too(self, client):
        """Failures for non-existent accounts are counted (no enumeration)."""
        from backend.config import settings

        for _ in range(settings.login_max_attempts):
            assert _login(client, email="nobody@test.com").status_code == 401
        assert _login(client, email="nobody@test.com").status_code == 429

    def test_other_accounts_unaffected(self, client, test_user, db):
        """Locking one email does not lock a different email from the same IP."""
        from backend.config import settings

        AuthService(db).create_user(
            email="other@test.com", password="otherpass", display_name="Other", role="user"
        )
        for _ in range(settings.login_max_attempts):
            _login(client)
        assert _login(client).status_code == 429
        assert _login(client, "other@test.com", "otherpass").status_code == 200

    def test_successful_logins_do_not_count(self, client, test_user):
        """Many successful logins never trigger the limit."""
        from backend.config import settings

        for _ in range(settings.login_max_attempts * 3):
            assert _login(client, password="correctpass").status_code == 200
        # The failure budget is still full afterwards.
        for _ in range(settings.login_max_attempts):
            assert _login(client).status_code == 401

    def test_success_resets_email_counter(self, client, test_user):
        """A successful login clears the email's failure count."""
        from backend.config import settings

        n = settings.login_max_attempts - 1
        for _ in range(n):
            assert _login(client).status_code == 401
        assert _login(client, password="correctpass").status_code == 200
        # Without the reset, these n more failures would cross the limit.
        for _ in range(n):
            assert _login(client).status_code == 401
        assert _login(client, password="correctpass").status_code == 200

    def test_lockout_expires(self, client, test_user):
        """After the lockout elapses, login works again."""
        from unittest.mock import patch

        from backend.config import settings

        base = 1000.0
        with patch("backend.utils.rate_limit.time.monotonic", return_value=base):
            for _ in range(settings.login_max_attempts):
                _login(client)
            assert _login(client, password="correctpass").status_code == 429
        later = base + settings.login_lockout_seconds + 5
        with patch("backend.utils.rate_limit.time.monotonic", return_value=later):
            assert _login(client, password="correctpass").status_code == 200

    def test_ip_limit_across_emails(self, client, test_user, monkeypatch):
        """Guessing across many emails from one IP trips the IP bucket."""
        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
        for i in range(3):
            assert _login(client, email=f"guess{i}@test.com").status_code == 401
        assert _login(client, email="guess99@test.com").status_code == 429
        assert _login(client, password="correctpass").status_code == 429

    def test_success_does_not_reset_ip_bucket(self, client, test_user, monkeypatch):
        """Logging in to an own account must not clear the IP failure count."""
        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
        assert _login(client, email="a@test.com").status_code == 401
        assert _login(client, email="b@test.com").status_code == 401
        assert _login(client, password="correctpass").status_code == 200
        assert _login(client, email="c@test.com").status_code == 401  # third IP failure
        assert _login(client, email="d@test.com").status_code == 429

    def test_ip_limit_can_be_disabled(self, client, monkeypatch):
        """LOGIN_IP_MAX_ATTEMPTS=0 turns off only the IP bucket."""
        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 0)
        for i in range(settings.login_max_attempts * 3):
            assert _login(client, email=f"guess{i}@test.com").status_code == 401

    def test_limiter_can_be_disabled(self, client, test_user, monkeypatch):
        """LOGIN_RATE_LIMIT_ENABLED=false skips the limiter entirely."""
        from backend.config import settings

        monkeypatch.setattr(settings, "login_rate_limit_enabled", False)
        for _ in range(settings.login_max_attempts * 3):
            assert _login(client).status_code == 401

    def test_limits_come_from_settings(self, client, test_user, monkeypatch):
        """The per-email limit is configurable."""
        from backend.config import settings

        monkeypatch.setattr(settings, "login_max_attempts", 2)
        assert _login(client).status_code == 401
        assert _login(client).status_code == 401
        assert _login(client).status_code == 429

    def test_passwords_not_logged(self, client, test_user, caplog):
        """Neither the wrong nor the correct password appears in logs."""
        import logging

        from backend.config import settings

        caplog.set_level(logging.DEBUG)
        for _ in range(settings.login_max_attempts + 1):
            _login(client, password="s3cret-guess-xyz")
        _login(client, password="correctpass")
        assert "s3cret-guess-xyz" not in caplog.text
        assert "correctpass" not in caplog.text


# -- Login rate limiting: concurrency and client IP -------------------


class TestLoginRateLimitConcurrency:
    """Parallel wrong guesses must not slip past the limit (B1)."""

    def test_concurrent_wrong_guesses_are_capped(self, test_user, monkeypatch):
        import threading
        import time

        from backend.config import settings
        from backend.services.audit_service import AuditService

        reached = []
        statuses = []
        guard = threading.Lock()

        def slow_authenticate(self, email, password):
            with guard:
                reached.append(1)
            time.sleep(0.2)  # stand-in for bcrypt, which releases the GIL
            return None

        monkeypatch.setattr(AuthService, "authenticate", slow_authenticate)
        monkeypatch.setattr(AuditService, "record", lambda self, *a, **k: None)

        n = 30
        barrier = threading.Barrier(n)

        def worker():
            c = TestClient(app)
            barrier.wait()
            r = _login(c)
            with guard:
                statuses.append(r.status_code)

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert len(statuses) == n
        assert len(reached) <= settings.login_max_attempts
        assert statuses.count(429) == n - len(reached)
        assert set(statuses) <= {401, 429}

    def test_success_releases_ip_slot_and_resets_email(self, client, test_user, monkeypatch):
        from backend.config import settings
        from backend.utils.rate_limit import _ip_store, _store

        assert _login(client, password="correctpass").status_code == 200
        assert "user@test.com" not in _store
        assert len(_ip_store["testclient"].timestamps) == 0
        monkeypatch.setattr(settings, "login_ip_max_attempts", 2)
        assert _login(client).status_code == 401
        assert _login(client, password="correctpass").status_code == 200
        assert _login(client).status_code == 401
        assert _login(client).status_code == 429


class TestLoginClientIp:
    """The IP bucket keys on request.client.host as the ASGI server resolves it (S2)."""

    @staticmethod
    def _fail(c, xff):
        return c.post(
            "/api/auth/login",
            json={"email": "nobody@test.com", "password": "wrongpass"},
            headers={"X-Forwarded-For": xff},
        )

    @staticmethod
    def _fail_as(c, email, xff):
        return c.post(
            "/api/auth/login",
            json={"email": email, "password": "wrongpass"},
            headers={"X-Forwarded-For": xff},
        )

    def test_spoofed_forwarded_for_without_proxy_middleware_is_ignored(self, client, monkeypatch):
        """Bare app: the header is never consulted, so rotating it cannot evade the bucket."""
        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
        for i in range(3):
            assert self._fail_as(client, f"u{i}@test.com", f"203.0.113.{i + 1}").status_code == 401
        assert self._fail_as(client, "u9@test.com", "203.0.113.200").status_code == 429

    def test_untrusted_client_cannot_spoof_through_uvicorn_proxy_headers(self, monkeypatch):
        """uvicorn trusts forwarded headers only from forwarded-allow-ips."""
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
        c = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1"))
        for i in range(3):
            assert self._fail_as(c, f"u{i}@test.com", f"203.0.113.{i + 1}").status_code == 401
        assert self._fail_as(c, "u9@test.com", "203.0.113.200").status_code == 429

    def test_trusted_proxy_forwarded_for_selects_the_bucket(self, monkeypatch):
        """From a trusted proxy the forwarded client address is the bucket key."""
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 2)
        c = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="testclient"))
        assert self._fail_as(c, "a@test.com", "198.51.100.1").status_code == 401
        assert self._fail_as(c, "b@test.com", "198.51.100.1").status_code == 401
        assert self._fail_as(c, "c@test.com", "198.51.100.2").status_code == 401  # other client
        assert self._fail_as(c, "d@test.com", "198.51.100.1").status_code == 429

    def test_request_from_loopback_is_bucketed_by_forwarded_client(self, monkeypatch):
        """Pinned: a request from 127.0.0.1 with X-Forwarded-For 198.51.100.7 uses that IP."""
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

        from backend.config import settings
        from backend.utils.rate_limit import _ip_store

        monkeypatch.setattr(settings, "login_ip_max_attempts", 2)
        c = TestClient(
            ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1"),
            client=("127.0.0.1", 50000),
        )
        assert self._fail_as(c, "a@test.com", "198.51.100.7").status_code == 401
        assert self._fail_as(c, "b@test.com", "198.51.100.7").status_code == 401
        assert set(_ip_store) == {"198.51.100.7"}
        assert self._fail_as(c, "c@test.com", "198.51.100.7").status_code == 429
        assert self._fail_as(c, "d@test.com", "198.51.100.8").status_code == 401

    def test_run_config_sets_forwarded_allow_ips_explicitly(self):
        """Phase 1A pins a non-wildcard forwarded-allow-ips via env (default loopback)."""
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        dockerfile = (root / "backend" / "Dockerfile").read_text()
        compose = (root / "docker-compose.yml").read_text()
        assert "forwarded-allow-ips" in dockerfile
        assert "FORWARDED_ALLOW_IPS:-127.0.0.1" in dockerfile
        assert "FORWARDED_ALLOW_IPS" in compose
        assert "--forwarded-allow-ips *" not in dockerfile
        assert "--forwarded-allow-ips *" not in compose
        assert 'FORWARDED_ALLOW_IPS: "*"' not in compose

    def test_trusted_proxy_spoofed_left_entries_are_ignored(self, monkeypatch):
        """The right-most untrusted entry wins, so a client-supplied prefix is harmless."""
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

        from backend.config import settings

        monkeypatch.setattr(settings, "login_ip_max_attempts", 2)
        c = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="testclient"))
        assert self._fail_as(c, "a@test.com", "10.9.9.1, 198.51.100.1").status_code == 401
        assert self._fail_as(c, "b@test.com", "10.9.9.2, 198.51.100.1").status_code == 401
        assert self._fail_as(c, "c@test.com", "10.9.9.3, 198.51.100.1").status_code == 429


class TestLoginHardening:
    """Lockout signal, fail-closed config, unknown-email timing and long passwords."""

    def test_lockout_is_audited_once_per_lockout(self, client, test_user, db):
        from backend.config import settings
        from backend.models.audit_event import AuditEvent

        for _ in range(settings.login_max_attempts):
            _login(client)
        for _ in range(3):  # the first starts the lockout, the rest are just blocked
            assert _login(client).status_code == 429
        events = db.query(AuditEvent).filter_by(action="auth.login_locked").all()
        assert len(events) == 1
        assert events[0].user_email == "user@test.com"
        assert "wrongpass" not in str(events[0].detail)

    def test_lockout_is_logged_without_email_or_password(self, client, test_user, caplog):
        import logging

        from backend.config import settings

        caplog.set_level(logging.INFO)
        for _ in range(settings.login_max_attempts + 1):
            _login(client, password="s3cret-guess-xyz")
        assert "Login lockout started" in caplog.text
        assert "user@test.com" not in caplog.text
        assert "s3cret-guess-xyz" not in caplog.text

    def test_unknown_email_still_verifies_a_dummy_hash(self, db, monkeypatch):
        """Known and unknown emails take the same bcrypt work (no timing oracle)."""
        import backend.services.auth_service as auth_service

        calls = []
        real = auth_service.verify_password

        def spy(password, password_hash):
            calls.append(password_hash)
            return real(password, password_hash)

        monkeypatch.setattr(auth_service, "verify_password", spy)
        assert AuthService(db).authenticate("nobody@test.com", "whatever") is None
        assert len(calls) == 1 and calls[0].startswith("$2")

    def test_over_72_byte_password_is_a_counted_failure_not_a_500(self, client, test_user):
        from backend.config import settings

        long_pw = "x" * 100
        for _ in range(settings.login_max_attempts):
            assert _login(client, password=long_pw).status_code == 401
        assert _login(client, password=long_pw).status_code == 429

    def test_over_72_byte_password_unknown_email(self, client):
        assert _login(client, email="nobody@test.com", password="x" * 100).status_code == 401

    def test_verify_password_rejects_over_72_bytes(self):
        from backend.services.auth_service import hash_password, verify_password

        h = hash_password("short-password")
        assert verify_password("short-password", h) is True
        assert verify_password("y" * 100, h) is False
