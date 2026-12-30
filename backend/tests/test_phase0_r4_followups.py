"""Phase 0 R4 hardening follow-ups (branch off develop @ 85ccb53).

R4-1: ASCII-only CLI values after NFKC/format strip; empty available-tools;
      wildcard/all in excluded-tools.
R4-2: Validate frozen step structure before consume (preview not burned).
R4-3/U1: CI pins nebulus-atom SHA (asserted via workflow text).
R4-4/U3: Real-parser skip is per-test; CI fails when atom missing.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from backend.services.cli_command_builder import (  # noqa: E402
    CliFlagPolicyError,
    build_cli_command,
)
from backend.services.overlord_service import OverlordService  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    PreviewError,
    get_preview_store,
    reset_preview_store,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


@pytest.fixture(autouse=True)
def _reset_previews():
    reset_preview_store()
    yield
    reset_preview_store()


# ── R4-3 / U1: pin nebulus-atom SHA ──────────────────────────────────────────


class TestR43PinAtomSha:
    def test_r43_ci_pins_nebulus_atom_sha_with_bump_comment(self):
        text = CI_WORKFLOW.read_text()
        assert "NEBULUS_ATOM_SHA:" in text
        match = re.search(r"NEBULUS_ATOM_SHA:\s*([0-9a-f]{40})", text)
        assert match, "CI must pin a 40-char nebulus-atom commit SHA"
        assert "To bump:" in text or "to bump" in text.lower()
        assert "checkout --detach" in text
        assert 'REQUIRE_NEBULUS_ATOM: "1"' in text


# ── R4-1: ASCII-only + empty available-tools + excluded-tools wildcards ──────


class TestR41AsciiOnlyCliValues:
    def test_r41_cyrillic_lookalike_false_rejected(self):
        # Cyrillic а (U+0430) looks like Latin a — stays non-ASCII after NFKC.
        cyrillic_false = "f\u0430lse"
        with pytest.raises(CliFlagPolicyError, match="non-ASCII"):
            build_cli_command(
                "copilot", "plan", "x", extra_args=[f"--sandbox={cyrillic_false}"]
            )

    def test_r41_cyrillic_lookalike_shell_rejected(self):
        cyrillic_shell = "sh\u0435ll"  # Cyrillic е (U+0435)
        with pytest.raises(CliFlagPolicyError, match="non-ASCII"):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=[f"--available-tools={cyrillic_shell}"],
            )

    def test_r41_lrm_and_soft_hyphen_normalized_then_checked(self):
        # LRM + soft-hyphen around false → strip → still "false" → reject.
        sneaky_false = "\u200efa\u00adlse"
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=[f"--sandbox={sneaky_false}"]
            )
        sneaky_shell = "sh\u200eell\u00ad"
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=[f"--available-tools={sneaky_shell}"],
            )

    def test_r41_empty_available_tools_rejected(self):
        with pytest.raises(CliFlagPolicyError, match="empty"):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--available-tools="]
            )
        with pytest.raises(CliFlagPolicyError, match="empty"):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--available-tools", ""]
            )

    def test_r41_excluded_tools_wildcard_and_all_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--excluded-tools=*"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--excluded-tools=all"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--excluded-tools", "read,*"],
            )


# ── R5-1 / V3: reject normalize-changing / whitespace; emit normalized argv ─


class TestR51NormalizeStableArgv:
    def test_r51_soft_hyphen_false_rejected(self):
        sneaky = "fa\u00adlse"
        with pytest.raises(CliFlagPolicyError, match="altered by normalization"):
            build_cli_command(
                "copilot", "plan", "x", extra_args=[f"--sandbox={sneaky}"]
            )

    def test_r51_nbsp_false_rejected(self):
        # NBSP NFKC → space; must not pass as a non-matching sandbox value.
        sneaky = "f\u00a0alse"
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=[f"--sandbox={sneaky}"]
            )

    def test_r51_argv_emits_normalized_value(self):
        cmd = build_cli_command(
            "copilot",
            "plan",
            "x",
            extra_args=["--model", "gpt-4", "--max-turns=3"],
        )
        assert "gpt-4" in cmd
        assert cmd[cmd.index("--model") + 1] == "gpt-4"
        assert "--max-turns=3" in cmd
        # No raw obfuscated originals present.
        assert all("\u00ad" not in t and "\u00a0" not in t for t in cmd)


# ── V2: bare --available-tools with no value ─────────────────────────────────


class TestV2BareAvailableTools:
    def test_v2_bare_available_tools_as_last_arg_rejected(self):
        with pytest.raises(CliFlagPolicyError, match="empty"):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--available-tools"]
            )

    def test_v2_bare_available_tools_before_other_flag_rejected(self):
        with pytest.raises(CliFlagPolicyError, match="empty"):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--available-tools", "--model", "gpt-4"],
            )


# ── R4-2: validate frozen steps before consume ───────────────────────────────


class TestR42ValidateBeforeConsume:
    def test_r42_malformed_step_fails_without_consuming(self):
        store = get_preview_store()
        preview = store.create(
            "overlord.dispatch",
            {
                "task": "run tests",
                "steps": [{"id": "s1"}],  # missing action + project
                "scope": {"projects": ["nebulus-core"]},
                "estimated_duration": 1,
                "requires_approval": False,
                "active_project": "nebulus-core",
                "token_budget": 50000,
            },
            created_by=1,
            created_by_role="admin",
        )
        store.approve(preview.preview_id, actor_id=1, actor_role="admin")

        svc = OverlordService.__new__(OverlordService)
        svc._dispatch = MagicMock()

        with pytest.raises(PreviewError, match="missing required fields"):
            svc.execute_preview(
                preview.preview_id,
                actor_id=1,
                actor_role="admin",
                content_hash=preview.content_hash,
            )

        assert store.get(preview.preview_id).state == "approved"
        svc._dispatch.execute.assert_not_called()


# ── R4-4 / U3: per-test skip vs CI fail ──────────────────────────────────────


class TestR44RealParserSkipPolicy:
    def test_r44_require_helper_skips_or_fails_by_env(self, monkeypatch):
        import importlib

        from backend.tests import test_phase0_r3_followup as mod

        monkeypatch.delenv("REQUIRE_NEBULUS_ATOM", raising=False)
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

        real_import_module = importlib.import_module

        def boom(name, package=None):
            if name.startswith("nebulus_swarm"):
                raise ImportError("forced missing atom")
            return real_import_module(name, package)

        monkeypatch.setattr(importlib, "import_module", boom)

        with pytest.raises(pytest.skip.Exception) as skipped:
            mod._require_nebulus_atom()
        assert "nebulus-atom not importable" in str(skipped.value)

        monkeypatch.setenv("REQUIRE_NEBULUS_ATOM", "1")
        with pytest.raises(pytest.fail.Exception) as failed:
            mod._require_nebulus_atom()
        assert "required in CI" in str(failed.value)

    def test_r44_cli_tests_do_not_require_atom(self):
        """CLI policy tests in the r3 module do not need nebulus_swarm."""
        cmd = build_cli_command("copilot", "plan", "hello")
        assert cmd[0] == "copilot"
        assert "--mode" in cmd
