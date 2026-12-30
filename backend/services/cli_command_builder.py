"""Single CLI command-line builder for Copilot and Grok agents.

Every CLI invocation must go through :func:`build_cli_command`. Approval-bypass
flags are only allowed when a sandboxed-worktree context with no write
credentials is asserted. Destructive ``--deny-tool`` entries are always added.

Caller ``extra_args`` are filtered against an allowlist of safe flags; bypass
and permission-override forms are rejected with case-insensitive matching and
``=`` / prefix variants.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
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
# ``--resume`` is intentionally omitted unless explicitly re-allowlisted later.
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
        "--sandbox",
        "--worktree",
        "--available-tools",
        "--excluded-tools",
        "--deny-tool",  # redundant with always-added denies; still safe
    }
)

# Flags whose values legitimately contain internal ASCII spaces (for example
# ``shell(git push)`` or compact ``{"type": "object"}`` JSON). All other flags
# still refuse any whitespace. Tabs, newlines and non-ASCII spaces are rejected
# everywhere; leading/trailing spaces are rejected even for these flags.
_SPACE_ALLOWED_FLAGS: frozenset[str] = frozenset({"--deny-tool", "--json-schema"})

# Explicit zero-width / soft-hyphen / bidi marks stripped before ASCII checks.
# Remaining Cf/Cc characters are also stripped via unicodedata.category.
_ZERO_WIDTH_CHARS = (
    "\u200b",  # ZERO WIDTH SPACE
    "\u200c",  # ZERO WIDTH NON-JOINER
    "\u200d",  # ZERO WIDTH JOINER
    "\ufeff",  # BOM / ZERO WIDTH NO-BREAK SPACE
    "\u2060",  # WORD JOINER
    "\u180e",  # MONGOLIAN VOWEL SEPARATOR
    "\u200e",  # LEFT-TO-RIGHT MARK (LRM)
    "\u200f",  # RIGHT-TO-LEFT MARK (RLM)
    "\u00ad",  # SOFT HYPHEN
)

# Values that disable sandboxing when passed to ``--sandbox``.
_SANDBOX_DISABLE_VALUES: frozenset[str] = frozenset(
    {"false", "0", "no", "off", "disabled", "none", ""}
)

# Tool names that must not appear in ``--available-tools``.
_FORBIDDEN_AVAILABLE_TOOLS: frozenset[str] = frozenset(
    {
        "shell",
        "bash",
        "zsh",
        "sh",
        "cmd",
        "powershell",
        "write",
        "edit",
        "apply_patch",
        "delete_file",
        "write_file",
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


def _flag_value_pair(
    token: str, next_token: str | None
) -> tuple[str, str | None, int]:
    """Return ``(flag_name, value, tokens_consumed)`` for ``--flag`` / ``--flag=v``."""
    name = _flag_name(token)
    if "=" in token:
        return name, token.split("=", 1)[1], 1
    if next_token is not None and not next_token.startswith("-"):
        return name, next_token, 2
    return name, None, 1


def _normalize_cli_value(value: str) -> str:
    """NFKC-normalize and strip zero-width / format / control chars."""
    text = unicodedata.normalize("NFKC", value)
    for ch in _ZERO_WIDTH_CHARS:
        text = text.replace(ch, "")
    cleaned: list[str] = []
    for ch in text:
        if ch in _ZERO_WIDTH_CHARS:
            continue
        if unicodedata.category(ch) in ("Cf", "Cc"):
            continue
        cleaned.append(ch)
    return "".join(cleaned)


def _assert_ascii_only(normalized: str, *, original: str) -> None:
    """After normalize+strip, values must be ASCII-only (catch lookalikes)."""
    if any(ord(ch) > 127 for ch in normalized):
        raise CliFlagPolicyError(
            f"Caller flag value {original!r} contains non-ASCII characters "
            "after normalization"
        )


def _assert_value_stable_and_no_whitespace(
    original: str,
    normalized: str,
    *,
    allow_internal_spaces: bool = False,
    allow_newlines: bool = False,
) -> None:
    """Reject values that change under normalize or contain whitespace.

    Soft-hyphen / format chars and NBSP (NFKC → space) must not reach argv
    as the raw original; callers either fail closed or emit the normalized
    form only when original already equals normalized.

    With ``allow_internal_spaces`` a plain ASCII space is permitted between
    non-space characters (no leading/trailing space). Newlines are refused
    even for ``--json-schema`` (P20-9 / R2-9): pass compact single-line JSON.
    """
    if allow_newlines:
        # Intentionally refuse newlines: keep the flag for call-site clarity but
        # fail with an explicit message so pretty-printed JSON is not accepted.
        if any(ch in "\n\r" for ch in original + normalized):
            raise CliFlagPolicyError(
                "Caller flag value for --json-schema must be compact single-line "
                "JSON (newlines are refused)"
            )
        has_bad_ws = any(
            ch.isspace() and ch != " " for ch in original + normalized
        ) or original != original.strip(" ")
    elif allow_internal_spaces:
        has_bad_ws = any(
            ch.isspace() and ch != " " for ch in original + normalized
        ) or original != original.strip(" ")
    else:
        has_bad_ws = any(ch.isspace() for ch in normalized) or any(
            ch.isspace() for ch in original
        )
    if has_bad_ws:
        raise CliFlagPolicyError(
            f"Caller flag value {original!r} contains whitespace"
        )
    if normalized != original:
        raise CliFlagPolicyError(
            f"Caller flag value {original!r} is altered by normalization "
            f"(normalized={normalized!r}); refusing obfuscated input"
        )


def _split_tool_list(normalized_value: str) -> list[str]:
    return [
        p.strip().lower().split("(", 1)[0].strip()
        for p in normalized_value.replace(";", ",").split(",")
        if p.strip()
    ]


def _tool_list_has_wildcard(tool: str) -> bool:
    return tool in ("*", "all") or "*" in tool or "?" in tool


def _validate_available_tools_value(normalized_value: str) -> None:
    if not normalized_value.strip():
        raise CliFlagPolicyError(
            "Caller must not pass empty --available-tools"
        )
    parts = _split_tool_list(normalized_value)
    if not parts:
        raise CliFlagPolicyError(
            "Caller must not pass empty --available-tools"
        )
    for tool in parts:
        if (
            _tool_list_has_wildcard(tool)
            or tool in _FORBIDDEN_AVAILABLE_TOOLS
            or "shell" in tool
        ):
            raise CliFlagPolicyError(
                f"Caller must not enable write/shell/wildcard tool "
                f"{tool!r} via --available-tools"
            )


def _validate_excluded_tools_value(normalized_value: str) -> None:
    for tool in _split_tool_list(normalized_value):
        if _tool_list_has_wildcard(tool):
            raise CliFlagPolicyError(
                f"Caller must not pass wildcard/all tool {tool!r} "
                "via --excluded-tools"
            )


def _validate_workdir_value(
    value: str,
    normalized_value: str,
    *,
    sandbox: SandboxContext | None,
) -> None:
    path = normalized_value.strip()
    slash_norm = path.replace("\\", "/")
    parts = [p for p in slash_norm.split("/") if p not in ("", ".")]
    if (
        not path
        or path == "/"
        or path == "~"
        or path.startswith("~/")
        or path.startswith("~\\")
        or ".." in parts
    ):
        raise CliFlagPolicyError(
            f"Caller workdir {value!r} is outside the allowed project mount"
        )
    expanded = os.path.expanduser(path)
    resolved = Path(expanded).resolve()
    mounts = sandbox.allowed_mounts if sandbox is not None else ()
    worktree = sandbox.worktree_path if sandbox is not None else None
    allowed = tuple(mounts) + ((worktree,) if worktree else ())
    if allowed:
        from backend.services.sandbox_contract import (
            SandboxEscapeError,
            assert_path_within_mounts,
        )

        try:
            assert_path_within_mounts(resolved, allowed)
        except SandboxEscapeError as exc:
            raise CliFlagPolicyError(
                f"Caller workdir {value!r} is outside the allowed "
                "project mount"
            ) from exc
    elif slash_norm.startswith("/") or resolved.is_absolute():
        # Without declared mounts, refuse absolute paths (e.g. ``/``).
        raise CliFlagPolicyError(
            f"Caller workdir {value!r} is outside the allowed project mount"
        )


def _validate_extra_flag_value(
    name: str,
    value: str | None,
    *,
    sandbox: SandboxContext | None,
) -> str | None:
    """Reject dangerous values; return the normalized value for argv emit.

    Bare ``--available-tools`` (value ``None``) is treated like empty.
    """
    if name == "--available-tools" and value is None:
        raise CliFlagPolicyError(
            "Caller must not pass empty --available-tools"
        )
    if value is None:
        return None
    normalized_value = _normalize_cli_value(value)
    _assert_value_stable_and_no_whitespace(
        value,
        normalized_value,
        allow_internal_spaces=name in _SPACE_ALLOWED_FLAGS,
        allow_newlines=name == "--json-schema",
    )
    _assert_ascii_only(normalized_value, original=value)
    if name == "--sandbox":
        if normalized_value.strip().lower() in _SANDBOX_DISABLE_VALUES:
            raise CliFlagPolicyError(
                f"Caller must not disable sandbox via --sandbox={value!r}"
            )
        return normalized_value
    if name == "--available-tools":
        _validate_available_tools_value(normalized_value)
        return normalized_value
    if name == "--excluded-tools":
        _validate_excluded_tools_value(normalized_value)
        return normalized_value
    if name in ("--workdir", "--cwd"):
        _validate_workdir_value(
            value, normalized_value, sandbox=sandbox
        )
        return normalized_value
    return normalized_value


def _sanitize_extra_args(
    extra_args: Sequence[str],
    *,
    sandbox: SandboxContext | None = None,
) -> list[str]:
    """Reject bypass/unsafe values; return argv with normalized flag values."""
    i = 0
    args = list(extra_args)
    sanitized: list[str] = []
    while i < len(args):
        raw_token = args[i]
        token = raw_token.strip()
        if not token:
            i += 1
            continue
        if is_bypass_flag_token(token) or token.lower() == "bypasspermissions":
            raise CliFlagPolicyError(
                f"Caller must not pass approval-bypass flag {token!r}; "
                "use mode='autopilot' with a SandboxContext instead"
            )
        if token.startswith("-") and raw_token != token:
            raise CliFlagPolicyError(
                f"Caller flag {raw_token!r} has surrounding whitespace"
            )
        name = _flag_name(token)
        if name.startswith("-"):
            if name not in _ALLOWED_EXTRA_FLAGS:
                raise CliFlagPolicyError(
                    f"Caller flag {token!r} is not on the Phase 0 allowlist"
                )
            nxt = args[i + 1] if i + 1 < len(args) else None
            flag_name, value, consumed = _flag_value_pair(token, nxt)
            if value is not None and is_bypass_flag_token(value):
                raise CliFlagPolicyError(
                    f"Caller must not pass approval-bypass value {value!r}"
                )
            normalized = _validate_extra_flag_value(
                flag_name, value, sandbox=sandbox
            )
            if value is None:
                sanitized.append(flag_name)
            elif "=" in token:
                sanitized.append(f"{flag_name}={normalized}")
            else:
                sanitized.extend([flag_name, normalized or ""])
            i += consumed
            continue
        # Bare values only valid as a previous flag's argument — reject orphans.
        raise CliFlagPolicyError(
            f"Unexpected bare argument {token!r} in extra_args"
        )
    return sanitized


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

    extra = _sanitize_extra_args(list(extra_args or ()), sandbox=sandbox)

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
