"""Round 4 regressions (R3-1 token split, ollama-init, network, audit, nits)."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
import yaml  # noqa: E402

from backend.services.redact import redact_text  # noqa: E402
from backend.services.runner.internal_auth import (  # noqa: E402
    MissingInternalTokenError,
    require_apply_token_at_startup,
    require_runner_token_at_startup,
    validate_token_pair,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestTokenIsolationR31:
    def test_compose_runner_lacks_apply_token_and_vice_versa(self):
        data = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
        runner = data["services"]["gantry-runner"]["environment"]
        apply = data["services"]["gantry-apply"]["environment"]
        api = data["services"]["gantry-api"]["environment"]
        assert "GANTRY_RUNNER_TOKEN" in runner
        assert "GANTRY_APPLY_TOKEN" not in runner
        assert "GANTRY_APPLY_TOKEN" in apply
        assert "GANTRY_RUNNER_TOKEN" not in apply
        assert "GANTRY_RUNNER_TOKEN" in api and "GANTRY_APPLY_TOKEN" in api

    def test_runner_refuses_apply_token_in_env(self, monkeypatch):
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", "r" * 32)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "a" * 32)
        with pytest.raises(MissingInternalTokenError, match="must not receive"):
            require_runner_token_at_startup()

    def test_apply_refuses_runner_token_in_env(self, monkeypatch):
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", "r" * 32)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "a" * 32)
        with pytest.raises(MissingInternalTokenError, match="must not receive"):
            require_apply_token_at_startup()

    def test_pair_still_validated_for_api(self, monkeypatch):
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", "r" * 32)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "a" * 32)
        assert validate_token_pair() == ("r" * 32, "a" * 32)


class TestOllamaInitR21:
    def test_ollama_depends_on_init_chown(self):
        data = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
        init = data["services"]["ollama-init"]
        ollama = data["services"]["ollama"]
        assert init["user"] == "0:0"
        cmd = init["command"]
        flat = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        assert "chown" in flat and "10001" in flat
        dep = ollama["depends_on"]["ollama-init"]
        assert dep["condition"] == "service_completed_successfully"


class TestNetworkP202:
    def test_api_off_edge_web_on_both_bridge_names(self):
        data = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
        assert "gantry-edge" not in data["services"]["gantry-api"]["networks"]
        web = data["services"]["gantry-web"]["networks"]
        assert "gantry-edge" in web and "gantry-internal" in web
        internal = data["networks"]["gantry-internal"]
        edge = data["networks"]["gantry-edge"]
        assert internal.get("internal") is True
        assert edge.get("internal") is not True
        assert internal["driver_opts"]["com.docker.network.bridge.name"] == (
            "br-gantry-int"
        )
        assert edge["driver_opts"]["com.docker.network.bridge.name"] == "br-gantry-edge"
        assert internal["ipam"]["config"][0]["subnet"] == "172.31.0.0/24"
        assert edge["ipam"]["config"][0]["subnet"] == "172.30.0.0/24"

    def test_docs_say_edge_not_internal_and_colima_ltm(self):
        for rel in (
            "docs/local-testing.md",
            "docker-compose.egress.yml",
            "AGENTS.md",
            "docs/AI_INSIGHTS.md",
            "docker-compose.yml",
        ):
            text = (REPO_ROOT / rel).read_text()
            assert "gantry-edge" in text
        local = (REPO_ROOT / "docs" / "local-testing.md").read_text()
        assert "NOT" in local.upper() or "not internal" in local.lower()
        assert "host.docker.internal" in local
        assert "isolation" in local.lower()
        assert "gantry-internal" in local


class TestPathGuardR32:
    def test_normalized_keys_and_new_names(self, tmp_path, monkeypatch):
        from backend.config import settings
        from backend.routers.mcp import assert_mcp_read_path_safe

        monkeypatch.setattr(settings, "mcp_read_roots", [str(tmp_path)])
        for args in (
            {"pAth": "/etc/passwd"},
            {"file.path": "/etc/passwd"},
            {"file path": "/etc/passwd"},
            {"fi\u200ble": "/etc/passwd"},
            {"base": "/etc/passwd"},
            {"include": "../x"},
            {"exclude": "/etc/x"},
            {"from": "/etc/x"},
            {"to": "/etc/x"},
            {"save_to": "/etc/x"},
            {"path": {"nested": "/etc/passwd"}},
            {"note": "\u223c/.ssh/id_rsa"},
        ):
            with pytest.raises(ValueError):
                assert_mcp_read_path_safe(args)

    def test_refuse_slash_and_relative_roots(self, monkeypatch):
        from backend.config import settings
        from backend.routers.mcp import assert_mcp_read_path_safe

        monkeypatch.setattr(settings, "mcp_read_roots", ["/"])
        with pytest.raises(ValueError, match="root"):
            assert_mcp_read_path_safe({"path": "ok.txt"})
        monkeypatch.setattr(settings, "mcp_read_roots", ["./rel"])
        with pytest.raises(ValueError, match="root"):
            assert_mcp_read_path_safe({"path": "ok.txt"})


class TestRedactR34:
    def test_lowercase_akia_and_secret_access_key(self):
        raw = (
            "akiaiosfodnn7example "
            "SecretAccessKey=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY "
            "AWS_SECRET_ACCESS_KEY wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        )
        out = redact_text(raw)
        assert "akiaiosfodnn7example" not in out.lower() or "[AWS_KEY_ID_REDACTED]" in out
        assert "wJalrXUtnFEMI" not in out
        assert "[REDACTED]" in out


class TestEmptyLlmUrl:
    def test_no_localhost_fallback(self, monkeypatch):
        import backend.platform as platform_mod

        monkeypatch.delenv("NEBULUS_LLM_URL", raising=False)
        monkeypatch.delenv("TABBY_HOST", raising=False)
        platform_mod._adapter = None
        platform_mod._adapter_loaded = True
        assert platform_mod.get_llm_base_url() == ""

    def test_health_warns_not_configured(self, monkeypatch):
        from fastapi.testclient import TestClient

        from backend.main import app

        monkeypatch.delenv("NEBULUS_LLM_URL", raising=False)
        monkeypatch.delenv("TABBY_HOST", raising=False)
        import backend.platform as platform_mod

        platform_mod._adapter = None
        platform_mod._adapter_loaded = True
        client = TestClient(app)
        data = client.get("/api/health").json()
        assert data["services"]["llm"] == "not_configured"
        assert data.get("llm_url") == ""


class TestGantryStartLogDoc:
    def test_docstring_mentions_env(self):
        text = (REPO_ROOT / "scripts" / "gantry_start.py").read_text()
        assert "GANTRY_START_LOG" in text
        assert 'os.environ.get("GANTRY_START_LOG")' in text


def test_compose_bridge_names_fit_linux_ifname_limit():
    """Linux interface names are at most 15 characters (IFNAMSIZ - 1).

    A longer com.docker.network.bridge.name makes docker network create fail
    with "numerical result out of range" (seen on Colima, Dec 25, 2026).
    """
    root = Path(__file__).resolve().parents[2]
    checked = 0
    for path in sorted(root.glob("docker-compose*.yml")):
        data = yaml.safe_load(path.read_text()) or {}
        for net_name, net in (data.get("networks") or {}).items():
            opts = (net or {}).get("driver_opts") or {}
            bridge = opts.get("com.docker.network.bridge.name")
            if bridge is None:
                continue
            checked += 1
            assert len(str(bridge)) <= 15, (
                f"{path.name}: network {net_name} bridge name {bridge!r} "
                f"is {len(str(bridge))} characters; max is 15"
            )
    assert checked >= 2, "expected bridge names on gantry-internal and edge"
