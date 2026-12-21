"""Single CLI command-line builder for Copilot and Grok agents.

Every CLI invocation must go through :func:`build_cli_command`. Approval-bypass
flags are only allowed when a sandboxed-worktree context with no write
credentials is asserted. Destructive ``--deny-tool`` entries are always added.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Sequence

CliName = Literal["copilot", "grok"]
RunMode = Literal["plan", "apply", "autopilot"]

# Destructive tool patterns always denied (Copilot/Grok --deny-tool).
# Keep names stable — unit tests assert exact flags.
DESTRUCTIVE_DENY_TOOLS: tuple[str, ...] = (
    "shell(git push)",
    "shell(git push --force)",
    "shell(git push -f)",
    "shell(rm)",
    "shell(rm -rf)",
    "shell(sudo)",
)

COPILOT_BYPASS_FLAGS: tuple[str, ...] = ("--autopilot", "--allow-all", "--yolo")
GROK_BYPASS_FLAGS: tuple[str, ...] = (
    "--always-approve",
    "--yolo",
    "--permission-mode",
    "bypassPermissions",
)

_ALL_BYPASS_TOKENS = frozenset(
    {
        "--autopilot",
        "--allow-all",
        "--yolo",
        "--always-approve",
        "bypassPermissions",
    }
)


class CliFlagPolicyError(ValueError):
    """Raised when the requested flags would violate the Phase 0 flag rule."""


@dataclass(frozen=True)
class SandboxContext:
    """Asserted sandbox facts for autopilot bypass flags.

    ``sandboxed_worktree`` must be True and ``has_write_credentials`` must be
    False before any approval-bypass flag is emitted.
    """

    sandboxed_worktree: bool = False
    has_write_credentials: bool = True
    allowed_mounts: tuple[str, ...] = field(default_factory=tuple)
    worktree_path: str | None = None

    def allows_bypass_flags(self) -> bool:
        return self.sandboxed_worktree and not self.has_write_credentials


def _deny_tool_args() -> list[str]:
    args: list[str] = []
    for tool in DESTRUCTIVE_DENY_TOOLS:
        args.extend(["--deny-tool", tool])
    return args


def _assert_no_caller_bypass(extra_args: Sequence[str]) -> None:
    for arg in extra_args:
        token = arg.strip()
        if token in _ALL_BYPASS_TOKENS or token == "bypassPermissions":
            raise CliFlagPolicyError(
                f"Caller must not pass approval-bypass flag {token!r}; "
                "use mode='autopilot' with a SandboxContext instead"
            )
        if token.startswith("--permission-mode"):
            raise CliFlagPolicyError(
                "Caller must not pass --permission-mode; "
                "the builder owns permission mode selection"
            )


def build_cli_command(  # noqa: C901
    cli: CliName,
    mode: RunMode,
    prompt: str,
    *,
    sandbox: SandboxContext | None = None,
    extra_args: Sequence[str] | None = None,
    binary: str | None = None,
) -> list[str]:
    """Build an argv list for a Copilot or Grok CLI invocation.

    Rules:
    * ``--deny-tool`` for each destructive pattern is always appended.
    * Bypass flags (Copilot ``--autopilot`` / ``--allow-all`` / ``--yolo``;
      Grok ``--always-approve`` / ``--yolo`` /
      ``--permission-mode bypassPermissions``) are emitted only when
      ``mode == "autopilot"`` and ``sandbox.allows_bypass_flags()``.
    * Plan and apply modes never receive bypass flags.
    """
    if cli not in ("copilot", "grok"):
        raise CliFlagPolicyError(f"Unsupported CLI: {cli}")
    if mode not in ("plan", "apply", "autopilot"):
        raise CliFlagPolicyError(f"Unsupported mode: {mode}")

    extra = list(extra_args or ())
    _assert_no_caller_bypass(extra)

    exe = binary or cli
    cmd: list[str] = [exe, "-p", prompt]

    if cli == "copilot":
        if mode == "plan":
            cmd.extend(["--mode", "plan"])
        elif mode == "apply":
            cmd.extend(["--mode", "default"])
        elif mode == "autopilot":
            if sandbox is None or not sandbox.allows_bypass_flags():
                raise CliFlagPolicyError(
                    "Copilot bypass flags require a sandboxed worktree "
                    "with no write credentials"
                )
            cmd.extend(["--autopilot", "--allow-all"])
    else:  # grok
        if mode == "plan":
            cmd.extend(["--permission-mode", "plan"])
        elif mode == "apply":
            cmd.extend(["--permission-mode", "default"])
        elif mode == "autopilot":
            if sandbox is None or not sandbox.allows_bypass_flags():
                raise CliFlagPolicyError(
                    "Grok bypass flags require a sandboxed worktree "
                    "with no write credentials"
                )
            cmd.extend(
                ["--always-approve", "--permission-mode", "bypassPermissions"]
            )

    cmd.extend(extra)
    cmd.extend(_deny_tool_args())

    # Final safety net: plan/apply argv must never contain bypass tokens.
    if mode in ("plan", "apply"):
        for token in cmd:
            if token in _ALL_BYPASS_TOKENS:
                raise CliFlagPolicyError(
                    f"Internal error: bypass flag {token!r} in {mode} mode"
                )
    return cmd
