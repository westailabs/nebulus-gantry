"""Health check endpoints for monitoring and load balancers.

Provides /api/health (detailed status) and /api/health/ready (k8s readiness probe).
No authentication required.
"""

import time

import httpx
from fastapi import APIRouter, Response
from pydantic import BaseModel

from backend.config import settings
from backend.platform import get_chroma_settings, get_llm_base_url

router = APIRouter(prefix="/api/health", tags=["health"])

_start_time: float = time.monotonic()

VERSION = "0.1.0-mva"


class HealthResponse(BaseModel):
    """Full health check response."""

    status: str
    version: str
    mode: str
    llm_url: str
    llm_reachable: bool
    services: dict[str, str]
    uptime_seconds: float
    runner_adapter: str = "mock"
    mock_adapter: bool = False
    warning: str | None = None
    gantry_env: str | None = None


class ReadyResponse(BaseModel):
    """Readiness probe response."""

    ready: bool


def _check_llm_reachable(llm_url: str) -> bool:
    """Check if the LLM endpoint is reachable with a 2s timeout."""
    try:
        resp = httpx.get(f"{llm_url}/health", timeout=2.0)
        return resp.status_code < 500
    except Exception:
        return False


def _check_chromadb_reachable() -> bool:
    """Check if ChromaDB is reachable with a 2s timeout."""
    chroma = get_chroma_settings()
    if chroma.get("mode") == "embedded":
        return True
    host = chroma.get("host", "localhost")
    port = chroma.get("port", 8000)
    try:
        resp = httpx.get(f"http://{host}:{port}/api/v1/heartbeat", timeout=2.0)
        return resp.status_code < 500
    except Exception:
        return False


@router.get("", response_model=HealthResponse)
def health() -> HealthResponse:
    """Full health check with service status."""
    llm_url = get_llm_base_url()
    llm_configured = bool(llm_url)
    llm_reachable = _check_llm_reachable(llm_url) if llm_configured else False
    chromadb_reachable = _check_chromadb_reachable()

    if not llm_configured:
        llm_status = "not_configured"
    elif llm_reachable:
        llm_status = "ok"
    else:
        llm_status = "unreachable"
    services = {
        "llm": llm_status,
        "chromadb": "ok" if chromadb_reachable else "unreachable",
    }

    all_ok = llm_configured and llm_reachable and chromadb_reachable
    mode = "overlord" if settings.overlord_routing_enabled else "standalone"
    adapter = getattr(settings, "runner_adapter", None)
    if not isinstance(adapter, str) or not adapter:
        adapter = "mock"
    gantry_env = getattr(settings, "gantry_env", None)
    if not isinstance(gantry_env, str):
        gantry_env = None
    mock = adapter == "mock"
    warning = None
    if mock:
        warning = "MOCK_ADAPTER_ACTIVE"
    if not llm_configured:
        warning = (
            f"{warning}; LLM not configured" if warning else "LLM not configured"
        )

    return HealthResponse(
        status="ok" if all_ok else "degraded",
        version=VERSION,
        mode=mode,
        llm_url=llm_url or "",
        llm_reachable=llm_reachable,
        services=services,
        uptime_seconds=round(time.monotonic() - _start_time, 2),
        runner_adapter=adapter,
        mock_adapter=mock,
        warning=warning,
        gantry_env=gantry_env or None,
    )


@router.get("/ready", response_model=ReadyResponse)
def readiness(response: Response) -> ReadyResponse:
    """Kubernetes-style readiness probe. Returns 503 if LLM is unset or unreachable."""
    llm_url = get_llm_base_url()
    if not llm_url:
        response.status_code = 503
        return ReadyResponse(ready=False)
    reachable = _check_llm_reachable(llm_url)
    if not reachable:
        response.status_code = 503
    return ReadyResponse(ready=reachable)
