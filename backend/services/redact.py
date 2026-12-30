"""Shared secret redaction for logs, CLI stderr, and audit-bound strings."""
from __future__ import annotations

import re

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "sk-[REDACTED]"),
    (re.compile(r"\bghp_[A-Za-z0-9_]{20,}"), "ghp_[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_[REDACTED]"),
    (re.compile(r"\bxai-[A-Za-z0-9_\-]{20,}"), "xai-[REDACTED]"),
    # AWS access key IDs (AKIA… / ASIA…), case-insensitive (R3-4).
    (
        re.compile(r"\b((?:AKIA|ASIA)[A-Z0-9]{16})\b", re.IGNORECASE),
        r"[AWS_KEY_ID_REDACTED]",
    ),
    # AWS_SECRET_ACCESS_KEY=… and SecretAccessKey=… (and space-separated forms).
    (
        re.compile(
            r"(?i)\b(AWS_SECRET_ACCESS_KEY|SecretAccessKey)"
            r"([\"']?\s*[=:]\s*|\s+)"
            r"(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=\-]+"), r"\1 [REDACTED]"),
    (
        re.compile(r"(?i)\b(Authorization:\s*Basic)\s+[A-Za-z0-9+/=]+"),
        r"\1 [REDACTED]",
    ),
    # user:pass@host in URLs
    (
        re.compile(r"(?i)(://)([^/\s:@]+):([^/\s@]+)(@)"),
        r"\1[REDACTED]:[REDACTED]\4",
    ),
    (
        re.compile(
            r"(?i)\b((?:[a-z0-9_.-]*)(?:password|passwd|pwd|secret|token|api[_-]?key))"
            r"([\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
        ),
        r"\1\2[REDACTED]",
    ),
)

DEFAULT_BYTE_CAP = 2000


def redact_text(text: str, *, byte_cap: int = DEFAULT_BYTE_CAP) -> str:
    """Mask secrets and truncate to ``byte_cap`` UTF-8 bytes."""
    out = text
    for pattern, repl in _REDACTIONS:
        out = pattern.sub(repl, out)
    encoded = out.encode("utf-8")
    if len(encoded) > byte_cap:
        out = encoded[:byte_cap].decode("utf-8", errors="ignore") + "…[truncated]"
    return out


def redact_log_line(line: str) -> str:
    """Redact secrets in a Docker log line without truncating redaction markers.

    Markers like ``[REDACTED]`` can be longer than the secret they replace, so
    the byte cap is generous relative to the original line.
    """
    return redact_text(
        line,
        byte_cap=max(len(line.encode("utf-8")) + 64, DEFAULT_BYTE_CAP),
    )
