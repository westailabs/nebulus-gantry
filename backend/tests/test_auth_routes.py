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
