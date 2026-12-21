"""Runner adapters (mock and Grok CLI)."""
from __future__ import annotations

import logging
import os

from backend.services.runner.adapters.base import PlanResult, RunnerAdapter
from backend.services.runner.errors import RunnerError

logger = logging.getLogger(__name__)

ADAPTER_NAMES = ("mock", "grok")


def _gantry_env() -> str:
    return (os.getenv("GANTRY_ENV") or "").strip().lower()


def get_adapter(name: str | None = None) -> RunnerAdapter:
    """Return the adapter for ``name`` (defaults to ``GANTRY_RUNNER_ADAPTER``).

    Mock remains the out-of-box default for local testing, but is refused when
    ``GANTRY_ENV=production`` is set explicitly (S1).
    """
    from backend.config import settings

    selected = (name or settings.runner_adapter or "mock").strip().lower()
    if selected == "mock":
        if _gantry_env() == "production":
            raise RunnerError(
                "MockAdapter is refused when GANTRY_ENV=production; "
                "set GANTRY_RUNNER_ADAPTER=grok (or another real adapter)"
            )
        logger.warning(
            "MOCK_ADAPTER_ACTIVE: GANTRY_RUNNER_ADAPTER=mock "
            "(local testing only; refused when GANTRY_ENV=production)"
        )
        from backend.services.runner.adapters.mock import MockAdapter

        return MockAdapter()
    if selected == "grok":
        from backend.services.runner.adapters.grok import GrokAdapter

        return GrokAdapter()
    raise RunnerError(
        f"Unknown runner adapter {selected!r}; expected one of {', '.join(ADAPTER_NAMES)}"
    )


__all__ = ["ADAPTER_NAMES", "PlanResult", "RunnerAdapter", "get_adapter"]
