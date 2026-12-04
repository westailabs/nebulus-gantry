"""Docker service management for Nebulus Gantry.

Provides container listing, restart, and log streaming capabilities for admin operations.
Gracefully degrades when Docker is not available (e.g., in CI or dev environments).

Security model (deny by default):

* The Docker connection is always explicit. ``create_docker_client`` builds
  ``docker.DockerClient(base_url=...)`` from ``GANTRY_DOCKER_HOST`` (or the standard
  ``DOCKER_HOST``). It never calls ``docker.from_env()``, so a Docker CLI context
  (for example ``colima``) can never be picked up implicitly. If neither variable is
  set, Docker management is disabled with a clear error instead of guessing.
* Only Gantry's own containers can be listed, restarted, or have logs read. A container
  is allowed when its exact name is in ``GANTRY_DOCKER_ALLOWED_CONTAINERS`` or its
  Docker Compose project label is in ``GANTRY_DOCKER_ALLOWED_PROJECTS``. Anything else
  raises ``ServiceAccessDenied`` (HTTP 403 at the router). Names that start with
  ``shared-`` (the shared LTM containers) are always denied, even if configured.
"""

import docker
import logging
import re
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
    "Docker connection is not configured. Set GANTRY_DOCKER_HOST (or DOCKER_HOST) to the "
    "Docker socket URL, for example unix:///var/run/docker.sock. Gantry no longer falls "
    "back to the Docker CLI context."
)


class DockerNotConfigured(RuntimeError):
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
    if "://" not in host:
        raise DockerNotConfigured(
            "GANTRY_DOCKER_HOST/DOCKER_HOST must be a URL such as unix:///var/run/docker.sock"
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
            return None
        try:
            container = self.client.containers.get(service_name)
        except docker.errors.NotFound:
            if explicit:
                return None
            raise ServiceAccessDenied("Service is not permitted")
        except Exception as e:
            # Inspect failed (daemon error): fail closed, nothing is restarted or read.
            logger.warning(f"Could not inspect {service_name}: {e}")
            return None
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
        self, service_name: str, tail: int = 100
    ) -> Generator[str, None, None]:
        """Stream log lines from one of Gantry's own containers by exact name.

        Args:
            service_name: Container name to stream logs from.
            tail: Number of historical lines to include before following.

        Yields:
            Decoded log lines as strings.

        Raises:
            ServiceAccessDenied: when the container is not one of Gantry's own.
        """
        container = self.authorize(service_name)
        if container is None or not self.available:
            return
        try:
            for chunk in container.logs(
                stream=True, follow=True, tail=tail, timestamps=True
            ):
                yield chunk.decode("utf-8", errors="replace").rstrip("\n")
        except Exception as e:
            logger.warning(f"Failed to stream logs for {service_name}: {e}")
