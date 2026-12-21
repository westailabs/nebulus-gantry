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
            [HTTPS_ORIGIN, "http://localhost:5173"],
            [],
        ],
    )
    def test_explicit_origins_are_accepted_with_https_enabled(self, origins):
        validate_cors_config(origins, allow_credentials=True, https_enabled=True)

    @pytest.mark.parametrize(
        "origins",
        [["http://localhost:5173", "http://localhost:3000"], ["http://127.0.0.1:3000"], ["http://[::1]:3000"], []],
    )
    def test_loopback_http_origins_are_accepted_without_https(self, origins):
        validate_cors_config(origins, allow_credentials=True, https_enabled=False)

    @pytest.mark.parametrize("origin", ["null", "NULL", " null "])
    @pytest.mark.parametrize("https_enabled", [False, True])
    def test_null_origin_is_refused(self, origin, https_enabled):
        with pytest.raises(InsecureConfigError, match="null"):
            validate_cors_config([HTTPS_ORIGIN, origin], allow_credentials=True, https_enabled=https_enabled)

    def test_https_origin_without_https_enabled_is_refused(self):
        # S1: proxy + CORS say https, but the Secure flag env was forgotten.
        with pytest.raises(InsecureConfigError, match="HTTPS_ENABLED"):
            validate_cors_config([HTTPS_ORIGIN], allow_credentials=True, https_enabled=False)

    def test_https_loopback_origin_without_https_enabled_is_accepted(self):
        validate_cors_config(["https://localhost:3000"], allow_credentials=True, https_enabled=False)

    @pytest.mark.parametrize("origin", ["http://gantry.example.com", "http://10.0.0.5:3000"])
    def test_plaintext_remote_origin_with_https_enabled_is_refused(self, origin):
        with pytest.raises(InsecureConfigError, match="http://"):
            validate_cors_config([HTTPS_ORIGIN, origin], allow_credentials=True, https_enabled=True)

    def test_error_messages_do_not_echo_origin_values(self):
        with pytest.raises(InsecureConfigError) as exc:
            validate_cors_config(["http://secret-host.internal"], allow_credentials=True, https_enabled=True)
        assert "secret-host" not in str(exc.value)

    def test_wildcard_without_credentials_is_not_this_checks_business(self):
        validate_cors_config(["*"], allow_credentials=False)


def _import_main(tmp_path, cors_origins, https_enabled="false"):
    env = {k: v for k, v in os.environ.items() if k not in ("CORS_ORIGINS", "BIND_HOST", "HTTPS_ENABLED")}
    env.update(
        {
            "CORS_ORIGINS": cors_origins,
            "HTTPS_ENABLED": https_enabled,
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
        result = _import_main(tmp_path, HTTPS_ORIGIN, https_enabled="true")
        assert result.returncode == 0, result.stderr

    def test_app_import_fails_fast_on_https_origin_without_https_enabled(self, tmp_path):
        result = _import_main(tmp_path, HTTPS_ORIGIN, https_enabled="false")
        assert result.returncode != 0
        assert "HTTPS_ENABLED" in result.stderr

    def test_app_import_fails_fast_on_null_origin(self, tmp_path):
        result = _import_main(tmp_path, f"{HTTPS_ORIGIN},null", https_enabled="true")
        assert result.returncode != 0
        assert "InsecureConfigError" in result.stderr

    def test_app_import_with_no_env_uses_safe_defaults(self, tmp_path):
        env = {k: v for k, v in os.environ.items() if k not in ("CORS_ORIGINS", "BIND_HOST", "HTTPS_ENABLED")}
        env.update({"DATABASE_URL": "sqlite:///:memory:", "GANTRY_DATA_DIR": str(tmp_path), "PYTHONPATH": str(REPO_ROOT)})
        code = (
            "from backend.config import settings;"
            "assert settings.bind_host == '127.0.0.1', settings.bind_host;"
            "assert '*' not in settings.cors_origins;"
            "assert settings.https_enabled is False"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120
        )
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
        validate_cors_config(origins, https_enabled=True)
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
        assert calls["kwargs"] == {
            "host": "127.0.0.1",
            "port": 8000,
            "proxy_headers": True,
            "forwarded_allow_ips": "127.0.0.1,::1",
        }

    def test_module_entrypoint_ignores_forwarded_allow_ips_env(self, monkeypatch):
        from backend import __main__ as entry

        calls = {}
        monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **kw: calls.update(kwargs=kw))
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
        entry.main()
        assert calls["kwargs"]["forwarded_allow_ips"] == "127.0.0.1,::1"
        assert "*" not in calls["kwargs"]["forwarded_allow_ips"]

    def test_module_entrypoint_port_is_configurable(self, monkeypatch):
        from backend import __main__ as entry

        calls = {}
        monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **kw: calls.update(kwargs=kw))
        monkeypatch.setattr(entry.settings, "bind_host", "127.0.0.1")
        monkeypatch.setenv("GANTRY_PORT", "8003")
        entry.main()
        assert calls["kwargs"]["port"] == 8003


class TestTransportWarnings:
    def _settings(self, bind_host, https_enabled):
        return config_module.Settings(bind_host=bind_host, https_enabled=https_enabled)

    def test_no_warning_on_loopback(self, caplog):
        with caplog.at_level("WARNING", logger="backend.config"):
            config_module.log_transport_warnings(self._settings("127.0.0.1", False))
        assert caplog.records == []

    def test_warns_when_not_loopback_and_https_disabled(self, caplog):
        with caplog.at_level("WARNING", logger="backend.config"):
            config_module.log_transport_warnings(self._settings("0.0.0.0", False))
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "not loopback" in text
        assert "HTTPS_ENABLED is false" in text

    def test_warns_only_about_bind_when_https_enabled(self, caplog):
        with caplog.at_level("WARNING", logger="backend.config"):
            config_module.log_transport_warnings(self._settings("0.0.0.0", True))
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "not loopback" in text
        assert "HTTPS_ENABLED is false" not in text


# ── Dockerfile / compose do not bind wide by default ─────────────────────────


class TestContainerBinds:
    def test_backend_dockerfile_does_not_hardcode_all_interfaces(self):
        """CMD uses BIND_HOST env; default forwarded-allow-ips stays non-wildcard."""
        text = (REPO_ROOT / "backend" / "Dockerfile").read_text()
        cmd = [line for line in text.splitlines() if line.startswith("CMD")][0]
        assert "0.0.0.0" not in cmd
        assert "${BIND_HOST}" in cmd or "BIND_HOST" in cmd
        assert "FORWARDED_ALLOW_IPS:-127.0.0.1" in cmd
        assert "forwarded-allow-ips *" not in cmd

    def test_compose_only_publishes_web_on_loopback(self):
        """Phase 1A: only gantry-web is published; api/runner/apply stay internal."""
        import yaml

        text = (REPO_ROOT / "docker-compose.yml").read_text()
        assert "network_mode: host" not in text
        assert "/var/run/docker.sock" not in text
        data = yaml.safe_load(text)
        services = data["services"]
        assert "gantry-web" in services and "gantry-api" in services
        assert "${GANTRY_HOST_BIND:-127.0.0.1}:${GANTRY_HOST_PORT:-3002}:8080" in text
        assert "ports" in services["gantry-web"]
        for name in ("gantry-api", "gantry-runner", "gantry-apply", "ollama"):
            if name in services:
                assert "ports" not in services[name], f"{name} must not publish ports"
        assert "FORWARDED_ALLOW_IPS" in text
        assert 'FORWARDED_ALLOW_IPS: "*"' not in text
        assert 'FORWARDED_ALLOW_IPS: "172.31.0.10"' in text
        assert "host.docker.internal:host-gateway" not in text
        assert data["networks"]["gantry-internal"].get("internal") is True


# ── Sample proxy configs ─────────────────────────────────────────────────────


class TestTlsSamples:
    nginx = (REPO_ROOT / "deploy" / "tls" / "nginx-gantry.conf.sample").read_text()
    caddy = (REPO_ROOT / "deploy" / "tls" / "Caddyfile.sample").read_text()

    def test_nginx_body_limit_covers_uploads(self):
        assert "client_max_body_size 12m;" in self.nginx

    def test_nginx_routes_api_straight_to_backend_port(self):
        assert "location /api/" in self.nginx
        assert "proxy_pass http://127.0.0.1:8003;" in self.nginx
        assert "location = /health" not in self.nginx

    def test_nginx_overwrites_forwarded_for(self):
        assert "proxy_set_header X-Forwarded-For $remote_addr;" in self.nginx
        assert "$proxy_add_x_forwarded_for" not in self.nginx
        assert "proxy_set_header X-Real-IP $remote_addr;" in self.nginx

    def test_nginx_tls_settings(self):
        assert "ssl_session_tickets off;" in self.nginx
        assert "ssl_session_cache   shared:SSL:10m;" in self.nginx
        assert "ssl_ciphers" in self.nginx and "GCM" in self.nginx and "CHACHA20-POLY1305" in self.nginx
        assert "HIGH:!aNULL" not in self.nginx and "CBC" not in self.nginx
        assert "server_tokens off;" in self.nginx

    def test_samples_start_hsts_low_and_add_headers(self):
        for text in (self.nginx, self.caddy):
            assert "max-age=300" in text
            assert "31536000" not in text.split("ramp")[0]
            assert "Referrer-Policy" in text
            assert "frame-ancestors 'self'" in text

    def test_caddy_health_route_is_not_stale(self):
        assert "handle /health" not in self.caddy
        assert "127.0.0.1:8003" in self.caddy
        assert "trusted_proxies" not in self.caddy.replace("Do not add trusted_proxies", "")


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

    def test_login_cookie_is_secure_when_request_scheme_is_https(self, monkeypatch):
        # S1: HTTPS_ENABLED forgotten, but the browser really used https (via a trusted proxy).
        monkeypatch.setattr(config_module.settings, "https_enabled", False)
        response = _login(TestClient(app, base_url="https://testserver"))
        assert response.status_code == 200
        assert "Secure" in _set_cookie_header(response)[0]

    def test_logout_cookie_is_secure_when_request_scheme_is_https(self, monkeypatch):
        monkeypatch.setattr(config_module.settings, "https_enabled", False)
        response = TestClient(app, base_url="https://testserver").post("/api/auth/logout")
        assert "Secure" in _set_cookie_header(response)[0]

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
