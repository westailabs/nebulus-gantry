"""Runner adapters (mock, Grok CLI, and local coding agent)."""
from __future__ import annotations

import logging
import os

from backend.services.runner.adapters.base import PlanResult, RunnerAdapter
from backend.services.runner.errors import RunnerError

logger = logging.getLogger(__name__)

ADAPTER_NAMES = ("mock", "grok", "local")
# Mock is only for explicit local/test environments (S1 / Round 3).
_MOCK_ALLOWED_ENVS = frozenset({"dev", "development", "test", "local"})


def _gantry_env() -> str:
    return (os.getenv("GANTRY_ENV") or "").strip().lower()


def mock_adapter_allowed(env: str | None = None) -> bool:
    """True when MockAdapter may run (GANTRY_ENV is explicitly dev/test/local)."""
    value = (env if env is not None else _gantry_env()).strip().lower()
    return value in _MOCK_ALLOWED_ENVS


def get_adapter(name: str | None = None) -> RunnerAdapter:
    """Return the adapter for ``name`` (defaults to ``GANTRY_RUNNER_ADAPTER``).

    Mock remains available for local testing only when ``GANTRY_ENV`` is
    explicitly ``dev`` / ``test`` / ``local`` (or ``development``). Any other
    value (including unset/empty or ``production``) refuses mock (S1).
    """
    from backend.config import settings

    selected = (name or settings.runner_adapter or "mock").strip().lower()
    if selected == "mock":
        env = _gantry_env()
        if not mock_adapter_allowed(env):
            raise RunnerError(
                "MockAdapter requires GANTRY_ENV to be one of "
                f"{', '.join(sorted(_MOCK_ALLOWED_ENVS))} "
                f"(got {env!r}); set GANTRY_RUNNER_ADAPTER=grok for real runs"
            )
        logger.warning(
            "MOCK_ADAPTER_ACTIVE: GANTRY_RUNNER_ADAPTER=mock "
            "(GANTRY_ENV=%s; local testing only)",
            env,
        )
        from backend.services.runner.adapters.mock import MockAdapter

        return MockAdapter()
    if selected == "grok":
        from backend.services.runner.adapters.grok import GrokAdapter

        return GrokAdapter()
    if selected == "local":
        from backend.services.runner.adapters.local import LocalAdapter

        return LocalAdapter()
    raise RunnerError(
        f"Unknown runner adapter {selected!r}; expected one of {', '.join(ADAPTER_NAMES)}"
    )


__all__ = ["ADAPTER_NAMES", "PlanResult", "RunnerAdapter", "get_adapter"]
