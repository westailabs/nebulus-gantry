"""Single CLI command-line builder for Copilot and Grok agents.

Every CLI invocation must go through :func:`build_cli_command`. Approval-bypass
flags are only allowed when a sandboxed-worktree context with no write
credentials is asserted. Destructive ``--deny-tool`` entries are always added.

Caller ``extra_args`` are filtered against an allowlist of safe flags; bypass
and permission-override forms are rejected with case-insensitive matching and
``=`` / prefix variants.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Sequence

CliName = Literal["copilot", "grok"]
RunMode = Literal["plan", "apply", "autopilot"]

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

# Flags a caller may pass via extra_args (values may follow as separate argv).
_ALLOWED_EXTRA_FLAGS: frozenset[str] = frozenset(
    {
        "--output-format",
        "--json-schema",
        "--max-turns",
        "--max-autopilot-continues",
        "--max-ai-credits",
        "--model",
        "--workdir",
        "--cwd",
        "--resume",
        "--sandbox",
        "--worktree",
        "--available-tools",
        "--excluded-tools",
        "--deny-tool",  # redundant with always-added denies; still safe
    }
)

# Normalized names (lowercase, no leading dashes) that are always forbidden
# when supplied by the caller.
_BYPASS_NAME_RE = re.compile(
    r"^(?:"
    r"autopilot|"
    r"allow[-_]?all(?:[-_].*)?|"
    r"allow[-_]?tool(?:s)?|"
    r"yolo|"
    r"always[-_]?approve|"
    r"permission[-_]?mode|"
    r"bypasspermissions?"
    r")$",
    re.IGNORECASE,
)


class CliFlagPolicyError(ValueError):
    """Raised when the requested flags would violate the Phase 0 flag rule."""


@dataclass(frozen=True)
class SandboxContext:
    """Asserted sandbox facts for autopilot bypass flags."""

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


def _flag_name(token: str) -> str:
    """Extract the flag name from ``--flag``, ``--flag=value``, or bare value."""
    raw = token.strip()
    if "=" in raw:
        raw = raw.split("=", 1)[0]
    return raw.lower()


def _normalized_flag_key(token: str) -> str:
    """Strip leading dashes and normalize separators for bypass matching."""
    name = _flag_name(token).lstrip("-")
    return name.replace("_", "-")


def is_bypass_flag_token(token: str) -> bool:
    """True if ``token`` is a bypass / permission-override flag form."""
    key = _normalized_flag_key(token)
    if not key:
        return False
    if key == "bypasspermissions" or key.startswith("bypasspermission"):
        return True
    # Rebuild a dashed form for the regex that expects allow-all style names.
    dashed = key
    return bool(_BYPASS_NAME_RE.match(dashed))


def _assert_no_caller_bypass(extra_args: Sequence[str]) -> None:
    """Reject bypass flags and unknown extras; allowlist permitted flags only."""
    i = 0
    args = list(extra_args)
    while i < len(args):
        token = args[i].strip()
        if not token:
            i += 1
            continue
        if is_bypass_flag_token(token) or token.lower() == "bypasspermissions":
            raise CliFlagPolicyError(
                f"Caller must not pass approval-bypass flag {token!r}; "
                "use mode='autopilot' with a SandboxContext instead"
            )
        name = _flag_name(token)
        if name.startswith("-"):
            if name not in _ALLOWED_EXTRA_FLAGS:
                raise CliFlagPolicyError(
                    f"Caller flag {token!r} is not on the Phase 0 allowlist"
                )
            # Consume optional value argv when not embedded via '='.
            if "=" not in token and i + 1 < len(args) and not args[i + 1].startswith("-"):
                # Values must not themselves be bypass tokens.
                if is_bypass_flag_token(args[i + 1]):
                    raise CliFlagPolicyError(
                        f"Caller must not pass approval-bypass value "
                        f"{args[i + 1]!r}"
                    )
                i += 2
                continue
        else:
            # Bare values only valid as a previous flag's argument — reject orphans.
            raise CliFlagPolicyError(
                f"Unexpected bare argument {token!r} in extra_args"
            )
        i += 1


def build_cli_command(  # noqa: C901
    cli: CliName,
    mode: RunMode,
    prompt: str,
    *,
    sandbox: SandboxContext | None = None,
    extra_args: Sequence[str] | None = None,
    binary: str | None = None,
) -> list[str]:
    """Build an argv list for a Copilot or Grok CLI invocation."""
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

    if mode in ("plan", "apply"):
        _assert_plan_apply_has_no_bypass(cmd, mode)
    return cmd


def _assert_plan_apply_has_no_bypass(cmd: list[str], mode: RunMode) -> None:
    """Final safety net: plan/apply argv must never enable bypass modes."""
    forbidden = {
        "--autopilot",
        "--allow-all",
        "--yolo",
        "--always-approve",
        "bypasspermissions",
    }
    for i, token in enumerate(cmd):
        name = _flag_name(token)
        key = name.lstrip("-").lower().replace("_", "-")
        if name.lower() in forbidden or key in {
            "autopilot", "allow-all", "yolo", "always-approve", "bypasspermissions",
        }:
            # --permission-mode plan|default is fine; only the value matters.
            if name == "--permission-mode":
                continue
            raise CliFlagPolicyError(
                f"Internal error: bypass flag {token!r} in {mode} mode"
            )
        if name == "--permission-mode":
            val = ""
            if "=" in token:
                val = token.split("=", 1)[1]
            elif i + 1 < len(cmd):
                val = cmd[i + 1]
            if val.lower().replace("_", "") == "bypasspermissions":
                raise CliFlagPolicyError(
                    f"Internal error: bypassPermissions in {mode} mode"
                )
