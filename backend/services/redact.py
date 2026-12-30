"""Shared secret redaction for logs, CLI stderr, and audit-bound strings."""
from __future__ import annotations

import re

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[PRIVATE_KEY_REDACTED]",
    ),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[JWT_REDACTED]",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "sk-[REDACTED]"),
    (re.compile(r"\bghp_[A-Za-z0-9_]{20,}"), "ghp_[REDACTED]"),
    (re.compile(r"\bgho_[A-Za-z0-9_]{20,}"), "gho_[REDACTED]"),
    (re.compile(r"\bghu_[A-Za-z0-9_]{20,}"), "ghu_[REDACTED]"),
    (re.compile(r"\bghs_[A-Za-z0-9_]{20,}"), "ghs_[REDACTED]"),
    (re.compile(r"\bghr_[A-Za-z0-9_]{20,}"), "ghr_[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_[REDACTED]"),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}"), "glpat-[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "xox-[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "AIza[REDACTED]"),
    (re.compile(r"\bya29\.[0-9A-Za-z_\-]{20,}"), "ya29.[REDACTED]"),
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
_HIGH_ENTROPY = re.compile(r"(?<![A-Za-z0-9+/=_\-])([A-Za-z0-9+/=_\-]{32,})(?![A-Za-z0-9+/=_\-])")
_PRIVATE_KEY_HEADER = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")


def _high_entropy(token: str) -> bool:
    classes = (
        any(char.islower() for char in token),
        any(char.isupper() for char in token),
        any(char.isdigit() for char in token),
        any(char in "+/=_-" for char in token),
    )
    return sum(classes) >= 3


def redact_explicit_secrets(text: str) -> str:
    """Mask labeled secret patterns. Never used to rewrite an apply diff."""
    out = text
    for pattern, repl in _REDACTIONS:
        out = pattern.sub(repl, out)
    return out


def redact_secrets(text: str) -> str:
    """Mask secrets without applying the log byte cap."""
    out = redact_explicit_secrets(text)

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1)
        if _high_entropy(token):
            return "[HIGH_ENTROPY_REDACTED]"
        return token

    return _HIGH_ENTROPY.sub(_replace, out)


def redact_diff_display(diff: str) -> str:
    """Return a display copy of a diff with explicit secrets masked.

    High-entropy matching is intentionally omitted so identifiers, filenames,
    and patch headers stay intact. The stored apply diff is never passed
    through this helper.
    """
    return redact_explicit_secrets(diff)


def added_line_secret(text: str) -> bool:
    """True when ``text`` contains an explicit secret pattern.

    Private-key headers match on their own so a PEM block split across added
    lines is refused instead of being collapsed into a redaction marker.
    """
    if _PRIVATE_KEY_HEADER.search(text):
        return True
    return redact_explicit_secrets(text) != text


def redact_text(text: str, *, byte_cap: int = DEFAULT_BYTE_CAP) -> str:
    """Mask secrets and truncate to ``byte_cap`` UTF-8 bytes."""
    out = redact_secrets(text)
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
