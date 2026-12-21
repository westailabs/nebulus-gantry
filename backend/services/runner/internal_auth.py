"""Internal service tokens for gantry-runner and gantry-apply.

Blank tokens fail closed. Each service holds **only** its own secret.
Pair checks (both set, length ≥32, distinct, no legacy shared token) run in
``gantry-api`` startup and ``scripts/gantry-start`` (Lookout R3-1 / N1/N2).
"""
from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException

INTERNAL_TOKEN_HEADER = "X-Gantry-Internal-Token"
MIN_TOKEN_LENGTH = 32


class MissingInternalTokenError(RuntimeError):
    """Raised when a required internal token is missing or insecure at start."""


def _raw(name: str) -> str:
    return (os.getenv(name) or "").strip()


def runner_token() -> str:
    return _raw("GANTRY_RUNNER_TOKEN")


def apply_token() -> str:
    return _raw("GANTRY_APPLY_TOKEN")


def _refuse_legacy_shared_token() -> None:
    legacy = _raw("GANTRY_INTERNAL_TOKEN")
    if legacy:
        raise MissingInternalTokenError(
            "GANTRY_INTERNAL_TOKEN is no longer accepted as a shared fallback. "
            "Set distinct GANTRY_RUNNER_TOKEN and GANTRY_APPLY_TOKEN "
            f"(each at least {MIN_TOKEN_LENGTH} characters) and remove "
            "GANTRY_INTERNAL_TOKEN from the environment."
        )


def _assert_ascii_token(name: str, value: str) -> None:
    """Refuse non-ASCII secrets with a clear error (R3-3), never TypeError."""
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
    """Validate runner + apply tokens (length, ASCII, distinct, no legacy).

    Called from gantry-api startup and gantry-start — not from runner/apply,
    which must not see each other's secrets (R3-1).
    """
    _refuse_legacy_shared_token()
    runner = require_nonblank_token("GANTRY_RUNNER_TOKEN", runner_token())
    apply = require_nonblank_token("GANTRY_APPLY_TOKEN", apply_token())
    if hmac.compare_digest(runner, apply):
        raise MissingInternalTokenError(
            "GANTRY_RUNNER_TOKEN and GANTRY_APPLY_TOKEN must be different secrets"
        )
    return runner, apply


def require_runner_token_at_startup() -> str:
    """Runner process: only its own token; refuse if apply token leaked into env."""
    _refuse_legacy_shared_token()
    if apply_token():
        raise MissingInternalTokenError(
            "gantry-runner must not receive GANTRY_APPLY_TOKEN "
            "(compromise could skip approval and call /internal/apply)"
        )
    return require_nonblank_token("GANTRY_RUNNER_TOKEN", runner_token())


def require_apply_token_at_startup() -> str:
    """Apply process: only its own token; refuse if runner token leaked into env."""
    _refuse_legacy_shared_token()
    if runner_token():
        raise MissingInternalTokenError(
            "gantry-apply must not receive GANTRY_RUNNER_TOKEN "
            "(services hold only their own secret)"
        )
    return require_nonblank_token("GANTRY_APPLY_TOKEN", apply_token())


def make_token_dependency(expected_getter):
    """Return a FastAPI dependency that compares the header to ``expected_getter()``."""

    def _dep(x_gantry_internal_token: str | None = Header(default=None)) -> None:
        expected = expected_getter()
        if not expected or len(expected) < MIN_TOKEN_LENGTH:
            raise HTTPException(
                status_code=503,
                detail="Internal token is not configured",
            )
        provided = x_gantry_internal_token or ""
        try:
            provided.encode("ascii")
            match = hmac.compare_digest(expected, provided)
        except (TypeError, UnicodeEncodeError):
            match = False
        if not match:
            raise HTTPException(status_code=401, detail="Invalid internal token")

    return _dep
