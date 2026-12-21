"""Runner adapters (mock and Grok CLI)."""
from __future__ import annotations

from backend.services.runner.adapters.base import PlanResult, RunnerAdapter
from backend.services.runner.errors import RunnerError

ADAPTER_NAMES = ("mock", "grok")


def get_adapter(name: str | None = None) -> RunnerAdapter:
    """Return the adapter for ``name`` (defaults to ``GANTRY_RUNNER_ADAPTER``)."""
    from backend.config import settings

    selected = (name or settings.runner_adapter or "mock").strip().lower()
    if selected == "mock":
        from backend.services.runner.adapters.mock import MockAdapter

        return MockAdapter()
    if selected == "grok":
        from backend.services.runner.adapters.grok import GrokAdapter

        return GrokAdapter()
    raise RunnerError(f"Unknown runner adapter {selected!r}; expected one of {', '.join(ADAPTER_NAMES)}")


__all__ = ["ADAPTER_NAMES", "PlanResult", "RunnerAdapter", "get_adapter"]
