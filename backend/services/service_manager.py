"""Platform-agnostic service management for Nebulus Gantry.

Uses the explicit Docker client for admin list, restart and logs. Those
routes never fall back to the nebulus-core platform adapter (Prime's
docker compose CLI or Edge's pm2), which would bypass the allowlist. If
Docker is not configured, they raise DockerNotConfigured (HTTP 503).
"""

import logging
import threading
from typing import Generator, Optional

from backend.services.docker_service import (
    DOCKER_NOT_CONFIGURED_MESSAGE,
    DockerNotConfigured,
    DockerService,
    ServiceAccessDenied,
    is_protected_name,
)

logger = logging.getLogger(__name__)


def _load_adapter() -> Optional[object]:
    """Load the platform adapter (reuses backend.platform's loader)."""
    try:
        from backend.platform import _load_adapter as load
        return load()
    except Exception:
        return None


class ServiceManager:
    """Platform-agnostic service management.

    Composes DockerService for admin list, restart and logs. Never falls back
    to the nebulus-core platform adapter; those routes return 503 when Docker
    is not configured.
    """

    def __init__(self) -> None:
        self._docker = DockerService()
        self._adapter = _load_adapter()

    @property
    def available(self) -> bool:
        """True only when the explicit Docker client is available.

        A loaded platform adapter does not make service management available:
        list, restart and logs never use the adapter.
        """
        return self._docker.available

    @property
    def unavailable_reason(self) -> Optional[str]:
        """Why Docker management is off (for example, no explicit Docker host), if it is."""
        return self._docker.unavailable_reason

    def _require_docker(self) -> None:
        """List, restart and logs need the explicit Docker client; never the adapter."""
        if not self._docker.available:
            raise DockerNotConfigured(
                self.unavailable_reason or DOCKER_NOT_CONFIGURED_MESSAGE
            )

    def authorize(self, name: str) -> None:
        """Raise ServiceAccessDenied unless ``name`` is one of Gantry's own services.

        Call before any restart or log request so denials surface as a clean 403.
        Raises DockerNotConfigured when Docker is not available, even if an
        adapter is loaded.
        """
        if is_protected_name(name):
            raise ServiceAccessDenied("Service is not permitted")
        self._require_docker()
        self._docker.authorize(name)

    @property
    def backend_type(self) -> str:
        """Return 'docker' or 'none'. The adapter is not a service backend."""
        if self._docker.available:
            return "docker"
        return "none"

    def list_services(self) -> list[dict]:
        """List Gantry's own containers. Never falls back to the adapter."""
        self._require_docker()
        return self._docker.list_services()

    def restart_service(self, name: str) -> bool:
        """Restart a Gantry container. Never falls back to the adapter."""
        if is_protected_name(name):
            raise ServiceAccessDenied("Service is not permitted")
        self._require_docker()
        return self._docker.restart_service(name)

    def stream_logs(
        self,
        name: str,
        tail: int = 100,
        *,
        slot_reserved: bool = False,
        stop_event: Optional[threading.Event] = None,
    ) -> Generator[str, None, None]:
        """Stream log lines from a Gantry container. Never falls back to the adapter."""
        if is_protected_name(name):
            raise ServiceAccessDenied("Service is not permitted")
        self._require_docker()
        yield from self._docker.stream_logs(
            name,
            tail=tail,
            slot_reserved=slot_reserved,
            stop_event=stop_event,
        )

    def close(self) -> None:
        """Close underlying service clients."""
        self._docker.close()
