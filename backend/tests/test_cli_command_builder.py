"""Unit tests for the Phase 0 CLI command builder flag policy."""
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.cli_command_builder import (  # noqa: E402
    COPILOT_BYPASS_FLAGS,
    DESTRUCTIVE_DENY_TOOLS,
    GROK_BYPASS_FLAGS,
    CliFlagPolicyError,
    SandboxContext,
    build_cli_command,
)


def _assert_deny_tools(cmd: list[str]) -> None:
    pairs = [
        cmd[i + 1]
        for i, tok in enumerate(cmd)
        if tok == "--deny-tool" and i + 1 < len(cmd)
    ]
    for tool in DESTRUCTIVE_DENY_TOOLS:
        assert tool in pairs


class TestCliCommandBuilder:
    def test_plan_mode_has_no_bypass_flags(self):
        for cli in ("copilot", "grok"):
            cmd = build_cli_command(cli, "plan", "do the thing")
            for flag in (*COPILOT_BYPASS_FLAGS, "--always-approve", "bypassPermissions"):
                assert flag not in cmd
            _assert_deny_tools(cmd)

    def test_apply_mode_has_no_bypass_flags(self):
        for cli in ("copilot", "grok"):
            cmd = build_cli_command(cli, "apply", "do the thing")
            assert "--autopilot" not in cmd
            assert "--allow-all" not in cmd
            assert "--yolo" not in cmd
            assert "--always-approve" not in cmd
            assert "bypassPermissions" not in cmd
            _assert_deny_tools(cmd)

    def test_autopilot_without_sandbox_refused(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command("copilot", "autopilot", "go")
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "grok",
                "autopilot",
                "go",
                sandbox=SandboxContext(
                    sandboxed_worktree=True,
                    has_write_credentials=True,
                ),
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "autopilot",
                "go",
                sandbox=SandboxContext(
                    sandboxed_worktree=False,
                    has_write_credentials=False,
                ),
            )

    def test_autopilot_in_safe_sandbox_allows_bypass(self):
        sandbox = SandboxContext(
            sandboxed_worktree=True,
            has_write_credentials=False,
            worktree_path="/work",
        )
        copilot = build_cli_command("copilot", "autopilot", "go", sandbox=sandbox)
        assert "--autopilot" in copilot
        assert "--allow-all" in copilot
        _assert_deny_tools(copilot)

        grok = build_cli_command("grok", "autopilot", "go", sandbox=sandbox)
        assert "--always-approve" in grok
        assert "--permission-mode" in grok
        assert "bypassPermissions" in grok
        _assert_deny_tools(grok)

    def test_caller_cannot_pass_bypass_via_extra_args(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--yolo"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "grok",
                "apply",
                "x",
                extra_args=["--permission-mode", "bypassPermissions"],
            )

    @pytest.mark.parametrize(
        "flag",
        [
            "--allow-all",
            "--allow-all=*",
            "--allow-all-tools",
            "--ALLOW-ALL",
            "--yolo",
            "--yolo=*",
            "--YOLO",
            "--allow-tool",
            "--allow-tools",
            "--always-approve",
            "--autopilot",
        ],
    )
    def test_bypass_flag_variants_rejected(self, flag):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command("copilot", "plan", "x", extra_args=[flag])

    def test_allow_tool_with_value_argv_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--allow-tool", "Shell"],
            )

    def test_unknown_extra_flag_rejected_by_allowlist(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--evil-flag"]
            )

    def test_allowed_extra_flag_passes(self):
        cmd = build_cli_command(
            "copilot",
            "plan",
            "x",
            extra_args=["--model", "gpt-4.1"],
        )
        assert "--model" in cmd
        assert "gpt-4.1" in cmd

    def test_grok_bypass_flag_constants(self):
        assert "--always-approve" in GROK_BYPASS_FLAGS
        assert "bypassPermissions" in GROK_BYPASS_FLAGS
