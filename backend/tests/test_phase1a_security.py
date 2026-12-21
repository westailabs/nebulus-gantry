"""Phase 1A security carry-overs (R3-2/T5, R3-5, N4, V1/R5-2, W1, W3, log stream)."""
from __future__ import annotations

import os
import threading
import time
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.config import (  # noqa: E402
    DEFAULT_PREVIEW_TTL_SECONDS,
    Settings,
    _get_docker_log_max_bytes,
    _get_docker_log_max_lines,
    _get_docker_log_max_seconds,
)
from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.routers.mcp import assert_mcp_read_path_safe  # noqa: E402
from backend.schemas.dispatch import DispatchContext, DispatchRequest  # noqa: E402
from backend.services.audit_service import AuditWriteError, AuditService  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.cli_command_builder import (  # noqa: E402
    CliFlagPolicyError,
    build_cli_command,
)
from backend.services.conversation_router import (  # noqa: E402
    SERVER_TRUST_LEVEL,
    ConversationRouter,
)
from backend.services.docker_service import (  # noqa: E402
    DockerService,
    redact_log_line,
)
from backend.services.overlord_service import OverlordService  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    PreviewError,
    get_preview_store,
    get_preview_ttl_seconds,
    reset_preview_store,
)


@pytest.fixture(autouse=True)
def _reset_previews():
    reset_preview_store()
    yield
    reset_preview_store()


# ── R3-2 / T5: MCP read-path bypasses ────────────────────────────────────────


class TestMcpReadPathBypasses:
    @pytest.mark.parametrize(
        "value",
        [
            "../etc/passwd",
            "a/../../etc/passwd",
            "%2e%2e/etc/passwd",
            "%2E%2E%2Fetc%2Fpasswd",
            "%252e%252e%252fetc",  # double-encoded
            "%25252e%25252e%25252fetc",  # triple-encoded
            "..\\windows\\system32",
            "a\\..\\..\\b",
            "%5c..%5cwin",
            "/etc/passwd",
            "%2fetc%2fpasswd",
            "\\\\server\\share",
            "C:\\Windows\\win.ini",
            "c:/windows",
            "~/secret",
            "%7e/secret",
            "file:///etc/passwd",
            "FILE:///etc/passwd",
            "file:%2f%2f%2fetc%2fpasswd",
            "file:/etc/passwd",
            "ok\x00.txt",
            "ok%00.txt",
            "\uff0e\uff0e/etc/passwd",  # fullwidth dots (NFKC -> "..")
            "a/.../b",
            "a/.. /b",
            "https://example.test/a/%2e%2e/b",
            "https://127.0.0.1:8002/",
            "http://127.0.0.1:8002/secret",
            "docs/\u00ad../etc/passwd",  # soft hyphen
            "docs/\u200b../etc/passwd",  # zero-width space
        ],
    )
    def test_bad_values_rejected_on_known_key(self, value):
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"path": value})

    @pytest.mark.parametrize(
        "key",
        [
            "path", "PATH", "paths", "file", "filename", "filepath", "target", "uri",
            "url", "dir", "directory", "folder", "source", "root", "cwd", "glob",
            "pattern", "location",
            "source_path", "SourcePath_FILE", "input_file", "log_filepath",
            "out_filename", "resource_uri", "work_dir",
        ],
    )
    def test_path_like_keys_are_checked(self, key):
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({key: "../x"})

    def test_nested_and_list_values_are_checked(self):
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"opts": {"output_path": "../x"}})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"files": [{"file": "/etc/passwd"}]})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"path": ["ok.txt", "%2e%2e/x"]})

    @pytest.mark.parametrize(
        "args",
        [
            {},
            None,
            {"path": "docs/readme.md"},
            {"path": "a/b.c/d..e"},
            {"file": ".hidden"},
            {"source_path": "src\\pkg\\mod.py"},
            {"uri": "docs/readme.md"},
            {"query": "plain-text-not-a-path", "pathology": "ok", "profile": "ok"},
            {"limit": 5, "recursive": True, "path": None},
        ],
    )
    def test_safe_or_unrelated_args_allowed(self, args, tmp_path, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(settings, "mcp_read_roots", [str(tmp_path)])
        assert_mcp_read_path_safe(args)

    def test_path_like_values_checked_even_under_unrelated_keys(self, tmp_path, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(settings, "mcp_read_roots", [str(tmp_path)])
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"pathway": "/etc/passwd"})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"note": "../x"})

    def test_empty_roots_fail_closed(self, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(settings, "mcp_read_roots", [])
        with pytest.raises(ValueError, match="not configured"):
            assert_mcp_read_path_safe({"path": "docs/readme.md"})

    def test_non_file_uri_rejected(self):
        with pytest.raises(ValueError, match="Non-file"):
            assert_mcp_read_path_safe({"uri": "https://example.test/a/b"})


# ── R3-5: trust_level is server-set ──────────────────────────────────────────


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    session = Session()
    try:
        yield session
    finally:
        session.close()
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture
def admin_user(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="admin@test.com",
        password="adminpass123",
        display_name="Admin",
        role="admin",
    )
    return user, auth.create_session(user.id)


def _approved_dispatch(task: str, user) -> object:
    store = get_preview_store()
    preview = store.create(
        "overlord.dispatch",
        {"task": task, "active_project": "nebulus-core", "token_budget": 1000},
        created_by=user.id,
        created_by_role=user.role,
    )
    store.approve(preview.preview_id, actor_id=user.id, actor_role=user.role)
    return preview


async def _collect(agen):
    return [event async for event in agen]


class TestServerSetTrustLevel:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("client_level", ["elevated", "full", "minimal", "bogus"])
    async def test_client_trust_level_not_used_for_dispatch(
        self, admin_user, client_level
    ):
        user, _ = admin_user
        task = "build auth feature for nebulus-core"
        preview = _approved_dispatch(task, user)
        request = DispatchRequest(
            user_message=task,
            preview_id=preview.preview_id,
            content_hash=preview.content_hash,
            context=DispatchContext(trust_level=client_level),
        )
        svc = MagicMock()
        svc.run_governance_check.return_value = {"approved": True, "violations": []}
        svc.dispatch_from_chat.return_value = {
            "status": "completed", "task_id": "t1", "reason": "ok",
        }
        with patch(
            "backend.services.overlord_service.get_overlord_service",
            return_value=svc,
        ):
            await _collect(ConversationRouter().route_message(request, actor=user))

        dispatched = svc.dispatch_from_chat.call_args[0][0]
        assert dispatched.context.trust_level == SERVER_TRUST_LEVEL == "standard"
        assert dispatched.context.trust_level != client_level


# ── N4: post-stream audit failure surfaces to the client ─────────────────────


class TestPostStreamAuditFailure:
    def _client(self, token):
        c = TestClient(app)
        c.cookies.set("session_token", token)
        return c

    def test_completed_stream_audit_failure_emits_error_and_no_done(
        self, admin_user
    ):
        _, token = admin_user
        client = self._client(token)
        router_svc = MagicMock()

        async def fake_route(request, actor=None):
            from backend.schemas.dispatch import result_event

            yield result_event("done", source="overlord")

        router_svc.route_message = fake_route
        with patch("backend.config.settings.overlord_routing_enabled", True), patch(
            "backend.services.conversation_router.get_conversation_router",
            return_value=router_svc,
        ), patch.object(
            AuditService, "record_required", side_effect=AuditWriteError("down")
        ):
            resp = client.post(
                "/api/chat/dispatch", json={"user_message": "what is python"}
            )
        assert resp.status_code == 200
        body = resp.text
        assert '"type": "error"' in body
        assert '"audit_failed": true' in body
        assert "[DONE]" not in body

    def test_completed_stream_audit_ok_still_sends_done(self, admin_user):
        _, token = admin_user
        client = self._client(token)
        router_svc = MagicMock()

        async def fake_route(request, actor=None):
            from backend.schemas.dispatch import result_event

            yield result_event("done", source="overlord")

        router_svc.route_message = fake_route
        with patch("backend.config.settings.overlord_routing_enabled", True), patch(
            "backend.services.conversation_router.get_conversation_router",
            return_value=router_svc,
        ):
            resp = client.post(
                "/api/chat/dispatch", json={"user_message": "what is python"}
            )
        assert "[DONE]" in resp.text
        assert "audit_failed" not in resp.text

    def test_fallback_path_audit_failure_emits_error_not_done_event(self, admin_user):
        _, token = admin_user
        client = self._client(token)

        class FakeLLM:
            last_error = None
            last_usage = None

            async def stream_chat(self, messages):
                yield "hello"

        with patch("backend.config.settings.overlord_routing_enabled", False), patch(
            "backend.routers.chat.LLMService", return_value=FakeLLM()
        ), patch.object(
            AuditService, "record_required", side_effect=AuditWriteError("down")
        ):
            resp = client.post(
                "/api/chat/dispatch", json={"user_message": "what is python"}
            )
        assert resp.status_code == 200
        assert '"audit_failed": true' in resp.text
        assert "event: done" not in resp.text


# ── V1 / R5-2: frozen-step validation ────────────────────────────────────────


def _payload(**over):
    base = {
        "task": "t",
        "steps": [
            {"id": "s1", "action": "test", "project": "p", "dependencies": []},
            {"id": "s2", "action": "build", "project": "p", "dependencies": ["s1"],
             "timeout": 30, "estimated_duration": 1.5},
        ],
        "scope": {"projects": ["p"]},
        "estimated_duration": 10,
    }
    base.update(over)
    return base


def _with_step(idx, **over):
    p = _payload()
    p["steps"][idx].update(over)
    return p


class TestFrozenStepValidation:
    def test_valid_payload_passes(self):
        OverlordService._validate_frozen_dispatch_payload(_payload())
        OverlordService._validate_frozen_dispatch_payload(
            _payload(estimated_duration=None, scope=None)
        )
        OverlordService._validate_frozen_dispatch_payload(
            _with_step(0, timeout=None, estimated_duration=None)
        )

    @pytest.mark.parametrize(
        "payload",
        [
            _with_step(1, timeout="30"),
            _with_step(1, timeout=True),
            _with_step(1, timeout=-1),
            _with_step(1, timeout=float("inf")),
            _with_step(1, timeout=float("nan")),
            _with_step(1, estimated_duration="soon"),
            _with_step(1, estimated_duration=[1]),
            _with_step(1, dependencies="s1"),
            _with_step(1, dependencies=[1]),
            _with_step(1, dependencies={"s1": 1}),
            _with_step(0, model_tier=5),
            _payload(estimated_duration="10"),
            _payload(estimated_duration=False),
            _payload(scope={"projects": "p"}),
            _payload(scope={"projects": [1]}),
            _payload(scope={"projects": [""]}),
            _payload(scope="p"),
        ],
    )
    def test_bad_types_rejected(self, payload):
        with pytest.raises(PreviewError):
            OverlordService._validate_frozen_dispatch_payload(payload)

    @pytest.mark.parametrize(
        "payload",
        [
            _with_step(1, dependencies=["nope"]),
            _with_step(1, dependencies=["s1", "ghost"]),
            _with_step(0, dependencies=["s0"]),
            _with_step(0, dependencies=["s1"]),  # s1 -> s2 -> s1 cycle
        ],
    )
    def test_bad_dependency_refs_rejected(self, payload):
        with pytest.raises(PreviewError):
            OverlordService._validate_frozen_dispatch_payload(payload)

    def test_duplicate_step_ids_rejected(self):
        p = _payload()
        p["steps"][1]["id"] = "s1"
        p["steps"][1]["dependencies"] = []
        with pytest.raises(PreviewError, match="duplicate"):
            OverlordService._validate_frozen_dispatch_payload(p)

    @pytest.mark.parametrize("field", ["id", "action", "project"])
    @pytest.mark.parametrize("bad", ["", "   ", 5, None, ["x"]])
    def test_non_empty_string_fields(self, field, bad):
        with pytest.raises(PreviewError):
            OverlordService._validate_frozen_dispatch_payload(
                _with_step(0, **{field: bad})
            )


# ── Preview TTL ──────────────────────────────────────────────────────────────


class TestPreviewTtl:
    def test_default_is_900(self, monkeypatch):
        monkeypatch.delenv("GANTRY_PREVIEW_TTL_SECONDS", raising=False)
        assert DEFAULT_PREVIEW_TTL_SECONDS == 900
        assert Settings().preview_ttl_seconds == 900

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("GANTRY_PREVIEW_TTL_SECONDS", "120")
        assert Settings().preview_ttl_seconds == 120

    def test_store_uses_configured_ttl(self):
        with patch("backend.services.preview_store.settings") as s:
            s.preview_ttl_seconds = 42
            assert get_preview_ttl_seconds() == 42
            p = get_preview_store().create("overlord.halt", {"x": 1})
        assert int((p.expires_at - p.created_at).total_seconds()) == 42


# ── W1 / R6-1 and W3: CLI value / flag whitespace ────────────────────────────


class TestCliWhitespace:
    def test_deny_tool_allows_internal_spaces(self):
        cmd = build_cli_command(
            "copilot", "plan", "x", extra_args=["--deny-tool", "shell(git commit)"]
        )
        assert "shell(git commit)" in cmd

    def test_deny_tool_equals_form_allows_internal_spaces(self):
        cmd = build_cli_command(
            "grok", "plan", "x", extra_args=["--deny-tool=shell(git commit)"]
        )
        assert "--deny-tool=shell(git commit)" in cmd

    def test_json_schema_allows_internal_spaces(self):
        schema = '{"type": "object", "properties": {"a": {"type": "string"}}}'
        cmd = build_cli_command(
            "grok", "plan", "x", extra_args=["--json-schema", schema]
        )
        assert schema in cmd

    def test_json_schema_refuses_newlines_with_clear_message(self):
        pretty = '{\n  "type": "object"\n}'
        with pytest.raises(CliFlagPolicyError, match="single-line"):
            build_cli_command(
                "grok", "plan", "x", extra_args=["--json-schema", pretty]
            )

    @pytest.mark.parametrize("flag", ["--deny-tool", "--json-schema"])
    @pytest.mark.parametrize(
        "value",
        [" lead", "trail ", "a\tb", "a\nb", "a\u00a0b", "a\u2003b", "a\u3000b"],
    )
    def test_space_flags_still_reject_odd_whitespace(self, flag, value):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command("copilot", "plan", "x", extra_args=[flag, value])

    @pytest.mark.parametrize(
        "flag", ["--model", "--output-format", "--sandbox", "--workdir",
                 "--available-tools", "--excluded-tools", "--max-turns"],
    )
    def test_other_flags_still_refuse_spaces(self, flag):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command("copilot", "plan", "x", extra_args=[flag, "a b"])

    def test_space_flags_stay_ascii_only(self):
        with pytest.raises(CliFlagPolicyError, match="non-ASCII"):
            build_cli_command(
                "copilot", "plan", "x",
                extra_args=["--deny-tool", "shell(git p\u0443sh)"],
            )

    @pytest.mark.parametrize(
        "token", [" --model", "--model ", "\t--model", "--model\n", " --deny-tool"]
    )
    def test_flag_name_with_surrounding_whitespace_rejected(self, token):
        with pytest.raises(CliFlagPolicyError, match="whitespace"):
            build_cli_command("copilot", "plan", "x", extra_args=[token, "gpt"])

    def test_flag_name_with_whitespace_equals_form_rejected(self):
        with pytest.raises(CliFlagPolicyError, match="whitespace"):
            build_cli_command("copilot", "plan", "x", extra_args=[" --model=gpt"])

    def test_clean_flag_name_still_accepted(self):
        cmd = build_cli_command(
            "copilot", "plan", "x", extra_args=["--model", "gpt-5"]
        )
        assert cmd[cmd.index("--model") + 1] == "gpt-5"


# ── Log-stream caps / redaction / reader shutdown ────────────────────────────


OWN = "nebulus-gantry-backend-1"


def _service(client):
    with patch(
        "backend.services.docker_service.create_docker_client", return_value=client
    ):
        return DockerService(allowed_containers=[], allowed_projects=["nebulus-gantry"])


def _client_with_logs(log_iter):
    container = MagicMock()
    container.name = OWN
    container.status = "running"
    container.labels = {"com.docker.compose.project": "nebulus-gantry"}
    container.logs.return_value = log_iter
    client = MagicMock()
    client.containers.get.return_value = container
    client.containers.list.return_value = [container]
    return client


class TestLogStreamHardening:
    def test_byte_cap_stops_stream(self):
        lines = [b"x" * 10 + b"\n" for _ in range(10)]
        svc = _service(_client_with_logs(iter(lines)))
        out = list(svc.stream_logs(OWN, max_lines=100, max_seconds=5, max_bytes=35))
        assert len(out) == 3  # 3 * 11 bytes = 33 <= 35; the 4th would exceed

    def test_config_defaults_and_ceilings(self, monkeypatch):
        monkeypatch.delenv("GANTRY_DOCKER_LOG_MAX_BYTES", raising=False)
        assert _get_docker_log_max_bytes() == 1_000_000
        monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_BYTES", "999999999999")
        assert _get_docker_log_max_bytes() == 50_000_000
        monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_LINES", "99999999")
        assert _get_docker_log_max_lines() == 100_000
        monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_SECONDS", "999999")
        assert _get_docker_log_max_seconds() == 3600.0
        monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_BYTES", "nope")
        with pytest.raises(ValueError):
            _get_docker_log_max_bytes()

    def test_call_site_limits_are_clamped(self):
        assert DockerService._log_stream_limits(10**9, 10**9, 10**12) == (
            100_000, 3600.0, 50_000_000,
        )

    @pytest.mark.parametrize(
        "raw,secret",
        [
            ("key sk-abcdef1234567890XYZ end", "sk-abcdef1234567890XYZ"),
            ("Authorization: Bearer abc.DEF-123_xyz== ok", "abc.DEF-123_xyz"),
            ("login password=hunter2 done", "hunter2"),
            ("DB_PASSWORD: s3cr3t!", "s3cr3t"),
            ('{"api_key": "abc123def"}', "abc123def"),
            ("token=ghp_abcdefghijklmnop", "ghp_abcdefghijklmnop"),
        ],
    )
    def test_redaction(self, raw, secret):
        out = redact_log_line(raw)
        assert secret not in out
        assert "[REDACTED]" in out

    def test_redaction_leaves_plain_lines(self):
        line = "2026-01-01T00:00:00Z INFO started server on port 8000"
        assert redact_log_line(line) == line

    def test_stream_yields_redacted_lines(self):
        svc = _service(
            _client_with_logs(iter([b"auth Bearer topsecrettoken\n", b"ok\n"]))
        )
        out = list(svc.stream_logs(OWN, max_lines=10, max_seconds=5))
        assert out == ["auth Bearer [REDACTED]", "ok"]

    def test_reader_thread_exits_when_consumer_closes_early(self):
        closed = threading.Event()

        class Endless:
            def __iter__(self):
                return self

            def __next__(self):
                return b"line\n"

            def close(self):
                closed.set()

        svc = _service(_client_with_logs(Endless()))
        gen = svc.stream_logs(OWN, max_lines=1000, max_seconds=30)
        assert next(gen) == "line"
        gen.close()
        assert closed.is_set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if not any(
                t.name == "gantry-docker-logs" and t.is_alive()
                for t in threading.enumerate()
            ):
                break
            time.sleep(0.05)
        assert not any(
            t.name == "gantry-docker-logs" and t.is_alive()
            for t in threading.enumerate()
        )
