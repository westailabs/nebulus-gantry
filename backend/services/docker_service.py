"""Docker service management for Nebulus Gantry.

Provides container listing, restart, and log streaming capabilities for admin operations.
Gracefully degrades when Docker is not available (e.g., in CI or dev environments).

Security model (deny by default):

* The Docker connection is always explicit. ``create_docker_client`` builds
  ``docker.DockerClient(base_url=...)`` from ``GANTRY_DOCKER_HOST`` only (never
  ``DOCKER_HOST`` or a CLI context). The URL must be ``unix://``; ``tcp://`` and
  every other scheme are refused. If the variable is unset, Docker management is
  disabled with a clear error instead of guessing.
* Only Gantry's own containers can be listed, restarted, or have logs read. A
  container is allowed when its exact name is in
  ``GANTRY_DOCKER_ALLOWED_CONTAINERS``, or (if configured) its Compose project
  label is in ``GANTRY_DOCKER_ALLOWED_PROJECTS`` (default: empty, so exact names
  are the default). Anything else raises ``ServiceAccessDenied`` (HTTP 403).
* Names that start with ``shared-`` (the shared LTM containers) are always
  denied, even if configured. That deny is name-prefix only: it does not look at
  labels or IDs, and a rename away from ``shared-*`` would no longer match it.
* Do not add a route that creates or relabels containers without re-reviewing
  this allowlist; the project-label rule trusts labels set at create time.
"""

import docker
import logging
import os
import re
import threading
import time
from typing import Generator, Optional

from backend.config import settings

logger = logging.getLogger(__name__)

COMPOSE_PROJECT_LABEL = "com.docker.compose.project"

# Containers that must never be reachable from the admin routes, whatever the
# allowlist says. ``shared-neo4j`` and ``shared-rag`` hold the shared LTM.
PROTECTED_PREFIXES = ("shared-",)

# Docker's own container-name grammar. Rejecting anything else up front also stops
# regex/filter tricks, since Docker name filters are substring/regex matches.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

DOCKER_NOT_CONFIGURED_MESSAGE = (
    "Docker connection is not configured. Set GANTRY_DOCKER_HOST to a unix:// "
    "socket URL, for example unix:///var/run/docker.sock. Gantry reads only that "
    "variable, accepts only unix://, and does not fall back to DOCKER_HOST or a "
    "Docker CLI context."
)

# Caps for admin log streaming (follow=True otherwise has no end).
DEFAULT_LOG_MAX_LINES = 1000
DEFAULT_LOG_MAX_SECONDS = 60.0
MAX_CONCURRENT_LOG_STREAMS = 3
_LOG_STREAM_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_LOG_STREAMS)


class DockerUnavailable(RuntimeError):
    """Docker management cannot complete this request."""


class DockerNotConfigured(DockerUnavailable):
    """No explicit Docker connection setting was provided."""


class ServiceAccessDenied(PermissionError):
    """The named container is not one of Gantry's own containers."""


def is_protected_name(name: str) -> bool:
    """True for container names that are never reachable (the shared-* LTM containers)."""
    return str(name).strip().lstrip("/").lower().startswith(PROTECTED_PREFIXES)


def create_docker_client(docker_host: Optional[str] = None) -> "docker.DockerClient":
    """Build a Docker client from an explicit ``base_url``; never from the CLI context."""
    host = settings.docker_host if docker_host is None else docker_host
    host = (host or "").strip()
    if not host:
        raise DockerNotConfigured(DOCKER_NOT_CONFIGURED_MESSAGE)
    if not host.startswith("unix:///") or host == "unix:///":
        raise DockerNotConfigured(
            "GANTRY_DOCKER_HOST must be a unix:// URL with an absolute socket path, "
            "for example unix:///var/run/docker.sock. Other schemes (including tcp://) "
            "are not accepted."
        )
    return docker.DockerClient(base_url=host)


class DockerService:
    def __init__(
        self,
        docker_host: Optional[str] = None,
        allowed_containers: Optional[list[str]] = None,
        allowed_projects: Optional[list[str]] = None,
    ):
        self.allowed_containers = frozenset(
            settings.docker_allowed_containers if allowed_containers is None else allowed_containers
        )
        self.allowed_projects = frozenset(
            settings.docker_allowed_projects if allowed_projects is None else allowed_projects
        )
        self.unavailable_reason: Optional[str] = None
        try:
            self.client = create_docker_client(docker_host)
            self._available = True
        except DockerNotConfigured as e:
            logger.error(f"Docker service management disabled: {e}")
            self.unavailable_reason = str(e)
            self.client = None
            self._available = False
        except Exception as e:
            logger.warning(f"Docker not available: {e}")
            self.unavailable_reason = "Docker is not reachable at the configured address"
            self.client = None
            self._available = False

    @property
    def available(self) -> bool:
        return self._available

    def close(self) -> None:
        """Close the Docker client and release file descriptors."""
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None
            self._available = False
            logger.info("Docker client closed")

    # ── Access control ───────────────────────────────────────────────────────

    def _is_allowed(self, container) -> bool:
        """True when this container object is one of Gantry's own."""
        name = str(container.name)
        if is_protected_name(name):
            return False
        if name in self.allowed_containers:
            return True
        labels = getattr(container, "labels", None) or {}
        return (
            isinstance(labels, dict)
            and labels.get(COMPOSE_PROJECT_LABEL) in self.allowed_projects
        )

    def authorize(self, service_name: str):
        """Return the allowed container named ``service_name``.

        Raises ServiceAccessDenied for anything that is not one of Gantry's own
        containers (including unknown names). Returns None only when an explicitly
        allowed name has no matching container. Runs before any restart or log call.
        """
        if (
            not isinstance(service_name, str)
            or not _NAME_RE.fullmatch(service_name)
            or is_protected_name(service_name)
        ):
            raise ServiceAccessDenied("Service is not permitted")
        explicit = service_name in self.allowed_containers
        if not explicit and not self.allowed_projects:
            raise ServiceAccessDenied("Service is not permitted")
        if not self.available:
            raise DockerNotConfigured(
                self.unavailable_reason or DOCKER_NOT_CONFIGURED_MESSAGE
            )
        try:
            container = self.client.containers.get(service_name)
        except docker.errors.NotFound:
            if explicit:
                return None
            raise ServiceAccessDenied("Service is not permitted")
        except DockerUnavailable:
            raise
        except Exception as e:
            # Inspect failed (daemon error): fail closed, nothing is restarted or read.
            logger.warning("Could not inspect container")
            raise DockerUnavailable("Docker could not inspect the container") from e
        # containers.get() also accepts IDs and ID prefixes: require the exact name.
        if str(container.name) != service_name or not self._is_allowed(container):
            raise ServiceAccessDenied("Service is not permitted")
        return container

    # ── Operations ───────────────────────────────────────────────────────────

    def list_services(self) -> list[dict]:
        """List Gantry's own containers (allowlisted names or compose projects)."""
        if not self.available:
            return []
        try:
            containers = self.client.containers.list(all=True)
            services = []
            for c in containers:
                if self._is_allowed(c):
                    services.append(
                        {
                            "name": c.name,
                            "status": c.status,
                            "container_id": c.short_id,
                        }
                    )
            return services
        except Exception as e:
            logger.warning(f"Failed to list services: {e}")
            return []

    def restart_service(self, service_name: str) -> bool:
        """Restart one of Gantry's own containers by exact name.

        Raises ServiceAccessDenied for any other container. Returns False when the
        container is missing or the restart fails.
        """
        container = self.authorize(service_name)
        if container is None or not self.available:
            return False
        try:
            container.restart()
            return True
        except Exception as e:
            logger.warning(f"Failed to restart {service_name}: {e}")
            return False

    def stream_logs(
        self,
        service_name: str,
        tail: int = 100,
        max_lines: Optional[int] = None,
        max_seconds: Optional[float] = None,
    ) -> Generator[str, None, None]:
        """Stream log lines from one of Gantry's own containers by exact name.

        The stream is capped by line count and duration (defaults
        DEFAULT_LOG_MAX_LINES and DEFAULT_LOG_MAX_SECONDS, overridable with
        GANTRY_DOCKER_LOG_MAX_LINES / GANTRY_DOCKER_LOG_MAX_SECONDS). Concurrent
        streams are limited to MAX_CONCURRENT_LOG_STREAMS.

        Raises:
            ServiceAccessDenied: when the container is not one of Gantry's own.
            DockerUnavailable: when the cap on concurrent streams is reached,
                or an inspect error occurs.
        """
        container = self.authorize(service_name)
        if container is None or not self.available:
            return
        if max_lines is None:
            max_lines = int(
                os.getenv("GANTRY_DOCKER_LOG_MAX_LINES") or DEFAULT_LOG_MAX_LINES
            )
        if max_seconds is None:
            max_seconds = float(
                os.getenv("GANTRY_DOCKER_LOG_MAX_SECONDS") or DEFAULT_LOG_MAX_SECONDS
            )
        max_lines = max(1, max_lines)
        max_seconds = max(1.0, float(max_seconds))
        if not _LOG_STREAM_SLOTS.acquire(blocking=False):
            raise DockerUnavailable("Too many log streams are already active")
        try:
            deadline = time.monotonic() + max_seconds
            yielded = 0
            for chunk in container.logs(
                stream=True, follow=True, tail=tail, timestamps=True
            ):
                if yielded >= max_lines or time.monotonic() >= deadline:
                    return
                yield chunk.decode("utf-8", errors="replace").rstrip("\n")
                yielded += 1
        except DockerUnavailable:
            raise
        except Exception:
            logger.warning("Failed to stream logs for a container")
        finally:
            _LOG_STREAM_SLOTS.release()
