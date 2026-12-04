"""Tests for blocker D: loopback bind, strict CORS origins, startup refusal, Secure cookie."""
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend import config as config_module  # noqa: E402
from backend.config import InsecureConfigError, validate_cors_config  # noqa: E402
from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.session import Session  # noqa: E402, F401
from backend.models.user import User  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
HTTPS_ORIGIN = "https://gantry.example.com"


# ── Startup refusal ──────────────────────────────────────────────────────────


class TestValidateCorsConfig:
    @pytest.mark.parametrize("origins", [["*"], [" * "], [HTTPS_ORIGIN, "*"], ["*", HTTPS_ORIGIN]])
    def test_wildcard_with_credentials_is_refused(self, origins):
        with pytest.raises(InsecureConfigError, match="CORS_ORIGINS"):
            validate_cors_config(origins, allow_credentials=True)

    def test_wildcard_is_refused_by_default(self):
        # The app runs with credentials on, so the default argument must refuse too.
        with pytest.raises(InsecureConfigError):
            validate_cors_config(["*"])

    @pytest.mark.parametrize(
        "origins",
        [
            [HTTPS_ORIGIN],
            [HTTPS_ORIGIN, "https://other.example.com"],
            ["http://localhost:5173", "http://localhost:3000"],
            [],
        ],
    )
    def test_explicit_origins_are_accepted(self, origins):
        validate_cors_config(origins, allow_credentials=True)

    def test_wildcard_without_credentials_is_not_this_checks_business(self):
        validate_cors_config(["*"], allow_credentials=False)


def _import_main(tmp_path, cors_origins):
    env = {k: v for k, v in os.environ.items() if k not in ("CORS_ORIGINS", "BIND_HOST", "HTTPS_ENABLED")}
    env.update(
        {
            "CORS_ORIGINS": cors_origins,
            "DATABASE_URL": "sqlite:///:memory:",
            "GANTRY_DATA_DIR": str(tmp_path),
            "PYTHONPATH": str(REPO_ROOT),
        }
    )
    return subprocess.run(
        [sys.executable, "-c", "import backend.main"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


class TestStartupRefusal:
    def test_app_import_fails_fast_on_wildcard_cors(self, tmp_path):
        result = _import_main(tmp_path, "*")
        assert result.returncode != 0
        assert "InsecureConfigError" in result.stderr
        assert "CORS_ORIGINS" in result.stderr

    def test_app_import_fails_fast_on_wildcard_among_origins(self, tmp_path):
        result = _import_main(tmp_path, f"{HTTPS_ORIGIN},*")
        assert result.returncode != 0
        assert "InsecureConfigError" in result.stderr

    def test_app_imports_with_explicit_https_origin(self, tmp_path):
        result = _import_main(tmp_path, HTTPS_ORIGIN)
        assert result.returncode == 0, result.stderr


# ── Allowed origins ──────────────────────────────────────────────────────────


class TestAllowedOrigins:
    def test_origins_parsed_from_env(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", f" {HTTPS_ORIGIN} , https://other.example.com ,")
        assert config_module._get_cors_origins() == [HTTPS_ORIGIN, "https://other.example.com"]

    def test_default_origins_have_no_wildcard(self, monkeypatch):
        monkeypatch.delenv("CORS_ORIGINS", raising=False)
        origins = config_module._get_cors_origins()
        assert origins
        assert "*" not in origins
        validate_cors_config(origins)

    def test_only_configured_https_origin_is_allowed(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", HTTPS_ORIGIN)
        origins = config_module._get_cors_origins()
        validate_cors_config(origins)
        mini = FastAPI()
        mini.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET"],
        )

        @mini.get("/ping")
        def ping():
            return {"ok": True}

        client = TestClient(mini)

        def preflight(origin):
            return client.options(
                "/ping", headers={"Origin": origin, "Access-Control-Request-Method": "GET"}
            )

        allowed = preflight(HTTPS_ORIGIN)
        assert allowed.headers.get("access-control-allow-origin") == HTTPS_ORIGIN
        assert allowed.headers.get("access-control-allow-credentials") == "true"
        for evil in ("https://evil.example.com", "http://gantry.example.com", "null"):
            denied = preflight(evil)
            assert denied.headers.get("access-control-allow-origin") != evil


# ── Bind host ────────────────────────────────────────────────────────────────


class TestBindHost:
    def test_default_bind_host_is_loopback(self, monkeypatch):
        monkeypatch.delenv("BIND_HOST", raising=False)
        assert config_module._get_bind_host() == "127.0.0.1"

    def test_bind_host_is_configurable(self, monkeypatch):
        monkeypatch.setenv("BIND_HOST", "::1")
        assert config_module._get_bind_host() == "::1"

    def test_module_entrypoint_uses_settings_bind_host(self, monkeypatch):
        from backend import __main__ as entry

        calls = {}
        monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **kw: calls.update(args=a, kwargs=kw))
        monkeypatch.setattr(entry.settings, "bind_host", "127.0.0.1")
        monkeypatch.delenv("GANTRY_PORT", raising=False)
        entry.main()
        assert calls["args"] == ("backend.main:app",)
        assert calls["kwargs"] == {"host": "127.0.0.1", "port": 8000}

    def test_module_entrypoint_port_is_configurable(self, monkeypatch):
        from backend import __main__ as entry

        calls = {}
        monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **kw: calls.update(kwargs=kw))
        monkeypatch.setattr(entry.settings, "bind_host", "127.0.0.1")
        monkeypatch.setenv("GANTRY_PORT", "8003")
        entry.main()
        assert calls["kwargs"]["port"] == 8003


# ── Session cookie Secure flag ───────────────────────────────────────────────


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
    session = TestSessionLocal()
    AuthService(session).create_user(
        email="user@test.com", password="correctpass", display_name="Test User", role="user"
    )
    session.close()
    yield
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _set_cookie_header(response):
    return [v for k, v in response.headers.multi_items() if k.lower() == "set-cookie"]


def _login(client):
    return client.post("/api/auth/login", json={"email": "user@test.com", "password": "correctpass"})


class TestSecureCookie:
    def test_default_setting_is_off(self, monkeypatch):
        monkeypatch.delenv("HTTPS_ENABLED", raising=False)
        assert config_module._get_https_enabled() is False

    def test_https_enabled_env_is_parsed(self, monkeypatch):
        monkeypatch.setenv("HTTPS_ENABLED", "true")
        assert config_module._get_https_enabled() is True

    def test_login_cookie_is_secure_when_https_enabled(self, monkeypatch):
        monkeypatch.setattr(config_module.settings, "https_enabled", True)
        response = _login(TestClient(app))
        assert response.status_code == 200
        cookie = _set_cookie_header(response)[0]
        assert cookie.startswith("session_token=")
        assert "Secure" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=strict" in cookie
        assert "Path=/api" in cookie

    def test_login_cookie_not_secure_when_https_disabled(self, monkeypatch):
        monkeypatch.setattr(config_module.settings, "https_enabled", False)
        response = _login(TestClient(app))
        cookie = _set_cookie_header(response)[0]
        assert "Secure" not in cookie
        assert "HttpOnly" in cookie

    def test_logout_cookie_is_secure_when_https_enabled(self, monkeypatch):
        monkeypatch.setattr(config_module.settings, "https_enabled", True)
        response = TestClient(app).post("/api/auth/logout")
        assert response.status_code == 200
        cookie = _set_cookie_header(response)[0]
        assert cookie.startswith("session_token=")
        assert "Secure" in cookie

    def test_logout_cookie_not_secure_when_https_disabled(self, monkeypatch):
        monkeypatch.setattr(config_module.settings, "https_enabled", False)
        response = TestClient(app).post("/api/auth/logout")
        cookie = _set_cookie_header(response)[0]
        assert "Secure" not in cookie
