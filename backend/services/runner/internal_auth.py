"""Internal service tokens for gantry-runner and gantry-apply.

Blank tokens fail closed. Tokens must be at least 32 characters, runner and
apply secrets must differ, and the legacy ``GANTRY_INTERNAL_TOKEN`` shared
fallback is refused (Lookout N1/N2 / Plumb R2-6).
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


def require_nonblank_token(name: str, value: str) -> str:
    if not value:
        raise MissingInternalTokenError(
            f"{name} must be set to a non-empty secret (at least "
            f"{MIN_TOKEN_LENGTH} characters); refusing to start"
        )
    if len(value) < MIN_TOKEN_LENGTH:
        raise MissingInternalTokenError(
            f"{name} must be at least {MIN_TOKEN_LENGTH} characters; "
            f"got length {len(value)}"
        )
    return value


def validate_token_pair() -> tuple[str, str]:
    """Validate runner + apply tokens (length, distinct, no legacy shared)."""
    _refuse_legacy_shared_token()
    runner = require_nonblank_token("GANTRY_RUNNER_TOKEN", runner_token())
    apply = require_nonblank_token("GANTRY_APPLY_TOKEN", apply_token())
    if hmac.compare_digest(runner, apply):
        raise MissingInternalTokenError(
            "GANTRY_RUNNER_TOKEN and GANTRY_APPLY_TOKEN must be different secrets"
        )
    return runner, apply


def require_runner_token_at_startup() -> str:
    runner, _ = validate_token_pair()
    return runner


def require_apply_token_at_startup() -> str:
    _, apply = validate_token_pair()
    return apply


def make_token_dependency(expected_getter):
    """Return a FastAPI dependency that compares the header to ``expected_getter()``."""

    def _dep(x_gantry_internal_token: str | None = Header(default=None)) -> None:
        expected = expected_getter()
        if not expected or len(expected) < MIN_TOKEN_LENGTH:
            raise HTTPException(
                status_code=503,
                detail="Internal token is not configured",
            )
        if not hmac.compare_digest(expected, x_gantry_internal_token or ""):
            raise HTTPException(status_code=401, detail="Invalid internal token")

    return _dep
