"""Internal service tokens for gantry-runner and gantry-apply.

Blank tokens fail closed. Each service holds **only** its own secret.
Pair checks live in ``backend.services.token_pair`` (stdlib-only) so
``scripts/gantry_start.py`` can validate without FastAPI (Lookout R4-1).
"""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from backend.services.token_pair import (  # noqa: F401 — re-export
    MIN_TOKEN_LENGTH,
    MissingInternalTokenError,
    apply_token,
    refuse_legacy_shared_token,
    require_nonblank_token,
    runner_token,
    validate_token_pair,
)

INTERNAL_TOKEN_HEADER = "X-Gantry-Internal-Token"


def require_runner_token_at_startup() -> str:
    """Runner process: only its own token; refuse if apply token leaked into env."""
    refuse_legacy_shared_token()
    if apply_token():
        raise MissingInternalTokenError(
            "gantry-runner must not receive GANTRY_APPLY_TOKEN "
            "(compromise could skip approval and call /internal/apply)"
        )
    return require_nonblank_token("GANTRY_RUNNER_TOKEN", runner_token())


def require_apply_token_at_startup() -> str:
    """Apply process: only its own token; refuse if runner token leaked into env."""
    refuse_legacy_shared_token()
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
