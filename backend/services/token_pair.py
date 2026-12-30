"""Stdlib-only runner/apply token pair validation (R4-1).

Used by ``gantry-api`` lifespan and ``scripts/gantry_start.py``. Must not
import FastAPI or other third-party packages — the start wrapper runs under
system ``python3`` which may lack the API stack.
"""
from __future__ import annotations

import hmac
import os

MIN_TOKEN_LENGTH = 32


class MissingInternalTokenError(RuntimeError):
    """Raised when a required internal token is missing or insecure."""


def _raw(name: str) -> str:
    return (os.getenv(name) or "").strip()


def runner_token() -> str:
    return _raw("GANTRY_RUNNER_TOKEN")


def apply_token() -> str:
    return _raw("GANTRY_APPLY_TOKEN")


def refuse_legacy_shared_token() -> None:
    legacy = _raw("GANTRY_INTERNAL_TOKEN")
    if legacy:
        raise MissingInternalTokenError(
            "GANTRY_INTERNAL_TOKEN is no longer accepted as a shared fallback. "
            "Set distinct GANTRY_RUNNER_TOKEN and GANTRY_APPLY_TOKEN "
            f"(each at least {MIN_TOKEN_LENGTH} characters) and remove "
            "GANTRY_INTERNAL_TOKEN from the environment."
        )


def _assert_ascii_token(name: str, value: str) -> None:
    """Refuse non-ASCII secrets with a clear error, never TypeError."""
    try:
        value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise MissingInternalTokenError(
            f"{name} must be ASCII-only; non-ASCII characters are refused"
        ) from exc


def require_nonblank_token(name: str, value: str) -> str:
    if not value:
        raise MissingInternalTokenError(
            f"{name} must be set to a non-empty secret (at least "
            f"{MIN_TOKEN_LENGTH} characters); refusing to start"
        )
    _assert_ascii_token(name, value)
    if len(value) < MIN_TOKEN_LENGTH:
        raise MissingInternalTokenError(
            f"{name} must be at least {MIN_TOKEN_LENGTH} characters; "
            f"got length {len(value)}"
        )
    return value


def validate_token_pair() -> tuple[str, str]:
    """Validate runner + apply tokens (length ≥32, ASCII, distinct, no legacy)."""
    refuse_legacy_shared_token()
    runner = require_nonblank_token("GANTRY_RUNNER_TOKEN", runner_token())
    apply = require_nonblank_token("GANTRY_APPLY_TOKEN", apply_token())
    if hmac.compare_digest(runner, apply):
        raise MissingInternalTokenError(
            "GANTRY_RUNNER_TOKEN and GANTRY_APPLY_TOKEN must be different secrets"
        )
    return runner, apply
