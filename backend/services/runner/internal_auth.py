"""Internal service tokens for gantry-runner and gantry-apply.

Blank tokens fail closed: the process must refuse to start (and callers must
refuse to send) when the expected secret is missing. Runner and apply use
separate secrets so compromise of one does not unlock the other.
"""
from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException

INTERNAL_TOKEN_HEADER = "X-Gantry-Internal-Token"


class MissingInternalTokenError(RuntimeError):
    """Raised when a required internal token is blank at process start."""


def _read_token(primary: str, *legacy: str) -> str:
    value = (os.getenv(primary) or "").strip()
    if value:
        return value
    for name in legacy:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def runner_token() -> str:
    return _read_token("GANTRY_RUNNER_TOKEN", "GANTRY_INTERNAL_TOKEN")


def apply_token() -> str:
    return _read_token("GANTRY_APPLY_TOKEN", "GANTRY_INTERNAL_TOKEN")


def require_nonblank_token(name: str, value: str) -> str:
    if not value:
        raise MissingInternalTokenError(
            f"{name} must be set to a non-empty secret; refusing to start "
            "(blank tokens fail open and are not allowed)"
        )
    return value


def require_runner_token_at_startup() -> str:
    return require_nonblank_token("GANTRY_RUNNER_TOKEN", runner_token())


def require_apply_token_at_startup() -> str:
    return require_nonblank_token("GANTRY_APPLY_TOKEN", apply_token())


def make_token_dependency(expected_getter):
    """Return a FastAPI dependency that compares the header to ``expected_getter()``."""

    def _dep(x_gantry_internal_token: str | None = Header(default=None)) -> None:
        expected = expected_getter()
        if not expected:
            raise HTTPException(
                status_code=503,
                detail="Internal token is not configured",
            )
        if not hmac.compare_digest(expected, x_gantry_internal_token or ""):
            raise HTTPException(status_code=401, detail="Invalid internal token")

    return _dep
