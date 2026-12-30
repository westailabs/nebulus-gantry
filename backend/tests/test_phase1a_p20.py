"""Regression tests for PR #20 security round (P20-1..10, B1–B4, S1–S4, N4, W2)."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
import yaml  # noqa: E402

from backend.services.redact import redact_text  # noqa: E402
from backend.services.runner.adapters.grok import grok_subprocess_env  # noqa: E402
from backend.services.runner.diffs import diff_paths  # noqa: E402
from backend.services.runner.apply_service import _tree_hash, apply_diff  # noqa: E402
from backend.services.runner.errors import InvalidDiffError, RunnerError  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def worktree(tmp_path, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "worktree_root", str(tmp_path / "worktrees"))
    return get_or_create_worktree("t-p20")


class TestComposeMountModes:
    def test_worktrees_ro_on_api_and_runner_rw_on_apply(self):
        data = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
        services = data["services"]

        def _vol_modes(svc_name: str) -> dict[str, bool | None]:
            modes: dict[str, bool | None] = {}
            for vol in services[svc_name].get("volumes", []):
                if isinstance(vol, str):
                    # short syntax "name:target" is RW
                    src = vol.split(":")[0]
                    modes[src] = False
                elif isinstance(vol, dict):
                    src = vol.get("source")
                    modes[src] = bool(vol.get("read_only"))
            return modes

        api = _vol_modes("gantry-api")
        runner = _vol_modes("gantry-runner")
        apply = _vol_modes("gantry-apply")
        assert api.get("gantry-worktrees") is True
        assert runner.get("gantry-worktrees") is True
        assert apply.get("gantry-worktrees") is False  # sole writer
        assert data["networks"]["gantry-internal"].get("internal") is True
        assert "gantry-workspaces" in data["volumes"]
        text = (REPO_ROOT / "docker-compose.yml").read_text()
        assert "host.docker.internal:host-gateway" not in text
        assert 'FORWARDED_ALLOW_IPS: "172.31.0.10"' in text
        assert "ipv4_address: 172.30.0.10" in text
        assert "ipv4_address: 172.31.0.10" in text
        # R3-1: runner/apply hold only their own token.
        runner_env = services["gantry-runner"]["environment"]
        apply_env = services["gantry-apply"]["environment"]
        assert "GANTRY_RUNNER_TOKEN" in runner_env
        assert "GANTRY_APPLY_TOKEN" not in runner_env
        assert "GANTRY_APPLY_TOKEN" in apply_env
        assert "GANTRY_RUNNER_TOKEN" not in apply_env
        # API off edge; web on both.
        api_nets = services["gantry-api"]["networks"]
        web_nets = services["gantry-web"]["networks"]
        assert "gantry-edge" not in api_nets
        assert "gantry-internal" in api_nets
        assert "gantry-edge" in web_nets and "gantry-internal" in web_nets


class TestGantryStartWorkspaces:
    def test_dry_run_mentions_creating_missing_workspaces(self, tmp_path, monkeypatch):
        from scripts import gantry_start as gs

        monkeypatch.setattr(gs, "WORKSPACES_DIR", tmp_path / "workspaces")
        monkeypatch.setattr(gs, "COMPOSE_FILE", REPO_ROOT / "docker-compose.yml")
        monkeypatch.setattr(gs, "REPO_ROOT", REPO_ROOT)
        lines = gs._ensure_workspaces(dry_run=True)
        assert any("would create" in line for line in lines)
        assert not (tmp_path / "workspaces").exists()
        created = gs._ensure_workspaces(dry_run=False)
        assert (tmp_path / "workspaces").is_dir()
        assert any("created" in line for line in created)


class TestSymlinkDiffAndTreeHash:
    def test_rejects_symlink_and_submodule_modes(self):
        symlink_diff = (
            "diff --git a/link b/link\n"
            "new file mode 120000\n"
            "index 0000000..1a2b3c4\n"
            "--- /dev/null\n"
            "+++ b/link\n"
            "@@ -0,0 +1 @@\n"
            "+/etc/passwd\n"
        )
        with pytest.raises(InvalidDiffError, match="120000"):
            diff_paths(symlink_diff)
        submodule = (
            "diff --git a/sub b/sub\n"
            "new file mode 160000\n"
            "index 0000000..abcdef0\n"
            "--- /dev/null\n"
            "+++ b/sub\n"
            "@@ -0,0 +1 @@\n"
            "+deadbeef\n"
        )
        with pytest.raises(InvalidDiffError, match="160000"):
            diff_paths(submodule)

    def test_tree_hash_does_not_follow_symlink(self, worktree):
        target = worktree / "secret.txt"
        target.write_text("secret-data")
        link = worktree / "link.txt"
        link.symlink_to(target)
        # Hashing the symlink path must not read through to secret contents.
        digest = _tree_hash(worktree, ["link.txt"])
        assert "secret" not in digest
        # Creating a symlink via apply must roll back.
        bad = (
            "diff --git a/evil b/evil\n"
            "new file mode 120000\n"
            "index 0000000..1111111\n"
            "--- /dev/null\n"
            "+++ b/evil\n"
            "@@ -0,0 +1 @@\n"
            "+/etc/passwd\n"
        )
        with pytest.raises(InvalidDiffError):
            apply_diff("p-sym", bad, str(worktree))


class TestGrokAllowlistEnv:
    def test_env_is_allowlisted_not_os_environ(self, monkeypatch):
        monkeypatch.setenv("PATH", "/usr/bin")
        monkeypatch.setenv("HOME", "/tmp")
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", "secret-runner")
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "secret-apply")
        monkeypatch.setenv("SECRET_KEY", "supersecret")
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_should_never_appear")
        monkeypatch.setenv("GROK_API_KEY", "xai-ok")
        monkeypatch.setenv("RANDOM_LEAK", "leak-me")
        env = grok_subprocess_env()
        assert env["PATH"] == "/usr/bin"
        assert env["HOME"] == "/tmp"
        assert env["GROK_API_KEY"] == "xai-ok"
        assert "RANDOM_LEAK" not in env
        assert "GANTRY_RUNNER_TOKEN" not in env
        assert "GANTRY_APPLY_TOKEN" not in env
        assert "SECRET_KEY" not in env
        assert "GITHUB_TOKEN" not in env


class TestMockProductionGuard:
    def test_mock_refused_in_production(self, monkeypatch):
        from backend.services.runner.adapters import get_adapter

        monkeypatch.setenv("GANTRY_ENV", "production")
        monkeypatch.setattr(
            "backend.config.settings.runner_adapter", "mock", raising=False
        )
        with pytest.raises(RunnerError, match="production"):
            get_adapter("mock")

    def test_mock_allowed_locally(self, monkeypatch):
        from backend.services.runner.adapters import get_adapter
        from backend.services.runner.adapters.mock import MockAdapter

        monkeypatch.setenv("GANTRY_ENV", "dev")
        adapter = get_adapter("mock")
        assert isinstance(adapter, MockAdapter)

    def test_mock_refused_when_env_unset(self, monkeypatch):
        from backend.services.runner.adapters import get_adapter

        monkeypatch.delenv("GANTRY_ENV", raising=False)
        with pytest.raises(RunnerError, match="GANTRY_ENV"):
            get_adapter("mock")


class TestRedactCliErrors:
    def test_redacts_and_caps(self):
        raw = "fail ghp_" + ("A" * 40) + " and xai-" + ("B" * 40) + ("!" * 5000)
        out = redact_text(raw)
        assert "ghp_[REDACTED]" in out
        assert "xai-[REDACTED]" in out
        assert "AAAA" not in out
        assert out.endswith("…[truncated]") or len(out.encode()) <= 2100


class TestInternalTokensFailClosed:
    def test_blank_tokens_refused(self, monkeypatch):
        from backend.services.runner.internal_auth import (
            MissingInternalTokenError,
            require_apply_token_at_startup,
            require_runner_token_at_startup,
        )

        monkeypatch.delenv("GANTRY_RUNNER_TOKEN", raising=False)
        monkeypatch.delenv("GANTRY_APPLY_TOKEN", raising=False)
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        with pytest.raises(MissingInternalTokenError):
            require_runner_token_at_startup()
        with pytest.raises(MissingInternalTokenError):
            require_apply_token_at_startup()

    def test_short_and_identical_and_legacy_refused(self, monkeypatch):
        from backend.services.runner.internal_auth import (
            MIN_TOKEN_LENGTH,
            MissingInternalTokenError,
            validate_token_pair,
        )

        short = "x" * (MIN_TOKEN_LENGTH - 1)
        long_a = "a" * MIN_TOKEN_LENGTH
        long_b = "b" * MIN_TOKEN_LENGTH
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", short)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", long_b)
        with pytest.raises(MissingInternalTokenError, match="at least"):
            validate_token_pair()
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", long_a)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", long_a)
        with pytest.raises(MissingInternalTokenError, match="different"):
            validate_token_pair()
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", long_b)
        monkeypatch.setenv("GANTRY_INTERNAL_TOKEN", long_a)
        with pytest.raises(MissingInternalTokenError, match="no longer accepted"):
            validate_token_pair()
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        assert validate_token_pair() == (long_a, long_b)

    def test_non_ascii_token_refused_cleanly(self, monkeypatch):
        from backend.services.runner.internal_auth import (
            MissingInternalTokenError,
            require_runner_token_at_startup,
        )

        monkeypatch.delenv("GANTRY_APPLY_TOKEN", raising=False)
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", "á" * 32)
        with pytest.raises(MissingInternalTokenError, match="ASCII"):
            require_runner_token_at_startup()


class TestMcpP20PathGuard:
    def test_zero_width_and_extra_keys(self, monkeypatch):
        from backend.routers.mcp import assert_mcp_read_path_safe
        from backend.config import settings

        monkeypatch.setattr(settings, "mcp_read_roots", [])
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"path": "a\u200b/../b"})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"glob": "../x"})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"cwd": "/etc"})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"url": "http://127.0.0.1:8002/"})

    def test_realpath_confined_to_roots(self, tmp_path, monkeypatch):
        from backend.routers.mcp import assert_mcp_read_path_safe
        from backend.config import settings

        root = tmp_path / "workspaces"
        root.mkdir()
        (root / "ok.txt").write_text("hi")
        monkeypatch.setattr(settings, "mcp_read_roots", [str(root)])
        assert_mcp_read_path_safe({"path": "ok.txt"})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"path": str(tmp_path / "outside.txt")})


class TestLegacyComposeMoved:
    def test_legacy_not_at_repo_root(self):
        assert not (REPO_ROOT / "docker-compose.legacy-host.yml").exists()
        assert (REPO_ROOT / "deploy" / "legacy" / "docker-compose.host.yml").is_file()
        assert (REPO_ROOT / "deploy" / "legacy" / "README.md").is_file()
        for path in (
            REPO_ROOT / "AGENTS.md",
            REPO_ROOT / "README.md",
            REPO_ROOT / "docs" / "AI_INSIGHTS.md",
        ):
            text = path.read_text()
            assert "docker-compose.legacy-host.yml" not in text
            assert "deploy/legacy/docker-compose.host.yml" in text


class TestPhase0GatesN4Label:
    def test_n4_describes_post_stream_audit_not_think_strip(self):
        text = (REPO_ROOT / "docs" / "phase-0-gates.md").read_text()
        # W2: Plumb N4 is the try_connect dead-code removal.
        assert "Plumb N4" in text
        n4_line = next(line for line in text.splitlines() if "Plumb N4" in line)
        assert "try_connect" in n4_line
        assert "Post-stream chat.dispatch audit / citation follow-up" in text
        assert "PR #4" in text or "<think>" in text
