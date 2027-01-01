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
    (re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{8,}"), "sk-[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])ghp_[A-Za-z0-9_]{20,}"), "ghp_[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])gho_[A-Za-z0-9_]{20,}"), "gho_[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])ghu_[A-Za-z0-9_]{20,}"), "ghu_[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])ghs_[A-Za-z0-9_]{20,}"), "ghs_[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])ghr_[A-Za-z0-9_]{20,}"), "ghr_[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}"), "github_pat_[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_\-]{16,}"), "glpat-[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9\-]{10,}"), "xox-[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{20,}"), "AIza[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])ya29\.[0-9A-Za-z_\-]{20,}"), "ya29.[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9])xai-[A-Za-z0-9_\-]{20,}"), "xai-[REDACTED]"),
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
_HIGH_CONFIDENCE = (
    _PRIVATE_KEY_HEADER,
    re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(
        r"(?<![A-Za-z0-9])(?:"
        r"ghp_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9_]{20,}|ghu_[A-Za-z0-9_]{20,}|"
        r"ghs_[A-Za-z0-9_]{20,}|ghr_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
        r"glpat-[A-Za-z0-9_\-]{16,}|xox[baprs]-[A-Za-z0-9\-]{10,}|"
        r"AIza[0-9A-Za-z_\-]{20,}|ya29\.[0-9A-Za-z_\-]{20,}|"
        r"sk-[A-Za-z0-9_\-]{8,}|xai-[A-Za-z0-9_\-]{20,})"
    ),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}", re.IGNORECASE),
    re.compile(
        r"""(?i)(?<![A-Za-z0-9_])(?:password|secret|token|api[_-]?key)\s*[=:]\s*(['"])[^'"]+\1"""
    ),
)
_WEAK_ASSIGN = re.compile(
    r"""(?i)\b([A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key))"""
    r"""\s*[=:]\s*(['"])([^'"]+)\2"""
)
_WEAK_JSON = re.compile(
    r"""(?i)["']([A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key))["']"""
    r"""\s*:\s*(['"])([^'"]+)\2"""
)
_WEAK_UNQUOTED = re.compile(
    r"""(?i)\b([A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key))"""
    r"""\s*(?<![=!<>])=(?!=)\s*([^\s'"$][^\s]*)"""
)
_WEAK_YAML = re.compile(
    r"""(?i)\b([A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key))"""
    r"""\s*:\s*([^\s'"$#][^\s#]*)"""
)
_NON_SECRET_LITERALS = frozenset({"none", "null", "nil", "true", "false", "undefined"})
_YAML_COMMENT = re.compile(r"\s+#.*$")
_CODE_REF = re.compile(
    r"""^(?:"""
    r"""\$\{?[A-Za-z_][A-Za-z0-9_]*\}?"""
    r"""|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+(?:\[[^\]]+\]|\([^)]*\))?"""
    r"""|[A-Za-z_][A-Za-z0-9_]*\([^)]*\)"""
    r""")$"""
)
_WEAK_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}")
_WEAK_URL = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")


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


def high_confidence_secret(text: str) -> bool:
    """True for prefixed tokens, PEM headers, JWTs, AWS keys, or quoted literals."""
    return any(pattern.search(text) for pattern in _HIGH_CONFIDENCE)


def _plain_literal(value: str) -> bool:
    if not value:
        return False
    return value.lower().rstrip(";,") not in _NON_SECRET_LITERALS


def _code_literal(value: str) -> bool:
    if not _plain_literal(value):
        return False
    return _CODE_REF.match(value.rstrip(";,")) is None


def weak_secret_warning(text: str) -> bool:
    """True for weaker secret-like text that should warn, not refuse."""
    if high_confidence_secret(text):
        return False
    if _WEAK_ASSIGN.search(text) or _WEAK_JSON.search(text):
        return True
    unquoted = _WEAK_UNQUOTED.search(text)
    if unquoted and _code_literal(unquoted.group(2)):
        return True
    yaml_text = _YAML_COMMENT.sub("", text)
    yaml_value = _WEAK_YAML.search(yaml_text)
    if yaml_value and _plain_literal(yaml_value.group(2)):
        # Prose such as "secret: see docs" is not a single secret token.
        if not yaml_text[yaml_value.end():].strip():
            return True
    if _WEAK_BEARER.search(text) or _WEAK_URL.search(text):
        return True
    for match in _HIGH_ENTROPY.finditer(text):
        if _high_entropy(match.group(1)):
            return True
    return False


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
