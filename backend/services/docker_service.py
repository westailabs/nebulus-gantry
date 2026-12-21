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
import queue
import re
import threading
import time
from typing import Generator, Optional

from backend.config import (
    DOCKER_LOG_MAX_BYTES_CEILING,
    DOCKER_LOG_MAX_BYTES_DEFAULT,
    DOCKER_LOG_MAX_LINES_CEILING,
    DOCKER_LOG_MAX_SECONDS_CEILING,
    settings,
)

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
DEFAULT_LOG_MAX_BYTES = DOCKER_LOG_MAX_BYTES_DEFAULT
LOG_MAX_LINES_CEILING = DOCKER_LOG_MAX_LINES_CEILING
LOG_MAX_SECONDS_CEILING = DOCKER_LOG_MAX_SECONDS_CEILING
LOG_MAX_BYTES_CEILING = DOCKER_LOG_MAX_BYTES_CEILING
MAX_CONCURRENT_LOG_STREAMS = 3
_LOG_STREAM_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_LOG_STREAMS)
_LOG_STREAM_SENTINEL = object()
# Poll interval so stop_event / disconnect is noticed without waiting for deadline.
_LOG_STREAM_POLL_SECONDS = 0.25
_LOG_STREAM_JOIN_SECONDS = 0.2


_LOG_REDACTIONS: tuple[tuple["re.Pattern[str]", str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "sk-[REDACTED]"),
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=\-]+"), r"\1 [REDACTED]"),
    (
        re.compile(
            r"(?i)\b((?:[a-z0-9_.-]*)(?:password|passwd|pwd|secret|token|api[_-]?key))"
            r"([\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
        ),
        r"\1\2[REDACTED]",
    ),
)


def redact_log_line(line: str) -> str:
    """Mask obvious secrets (``sk-`` keys, bearer tokens, password=...) in a log line."""
    for pattern, repl in _LOG_REDACTIONS:
        line = pattern.sub(repl, line)
    return line


def try_acquire_log_stream_slot() -> bool:
    """Reserve one concurrent log-stream slot. Returns False when the cap is hit."""
    return _LOG_STREAM_SLOTS.acquire(blocking=False)


def release_log_stream_slot() -> None:
    """Release a slot previously taken by ``try_acquire_log_stream_slot``."""
    _LOG_STREAM_SLOTS.release()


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

    @staticmethod
    def _log_stream_limits(
        max_lines: Optional[int],
        max_seconds: Optional[float],
        max_bytes: Optional[int] = None,
    ) -> tuple[int, float, int]:
        if max_lines is None:
            max_lines = settings.docker_log_max_lines
        if max_seconds is None:
            max_seconds = settings.docker_log_max_seconds
        if max_bytes is None:
            max_bytes = settings.docker_log_max_bytes
        return (
            min(max(1, int(max_lines)), LOG_MAX_LINES_CEILING),
            min(max(1.0, float(max_seconds)), LOG_MAX_SECONDS_CEILING),
            min(max(1, int(max_bytes)), LOG_MAX_BYTES_CEILING),
        )

    @staticmethod
    def _close_log_iterator(log_iter: object) -> None:
        close = getattr(log_iter, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    @staticmethod
    def _iter_capped_log_lines(  # noqa: C901
        log_iter: object,
        max_lines: int,
        max_seconds: float,
        stop_event: Optional[threading.Event] = None,
        max_bytes: Optional[int] = None,
    ) -> Generator[str, None, None]:
        """Yield redacted log lines until line/byte/time caps; works for idle streams."""
        if max_bytes is None:
            max_bytes = settings.docker_log_max_bytes
        deadline = time.monotonic() + max_seconds
        chunks: queue.Queue = queue.Queue(maxsize=1)
        reader_stop = threading.Event()

        def _put(item: object) -> bool:
            """Block on a full queue only until the consumer stops or closes."""
            while not reader_stop.is_set():
                try:
                    chunks.put(item, timeout=_LOG_STREAM_POLL_SECONDS)
                    return True
                except queue.Full:
                    continue
            return False

        def _reader() -> None:
            try:
                for chunk in log_iter:  # type: ignore[attr-defined]
                    if reader_stop.is_set() or not _put(chunk):
                        return
            except Exception:
                if not reader_stop.is_set():
                    logger.warning("Failed to stream logs for a container")
            finally:
                _put(_LOG_STREAM_SENTINEL)

        reader = threading.Thread(target=_reader, name="gantry-docker-logs", daemon=True)
        reader.start()
        try:
            yielded = 0
            total_bytes = 0
            while yielded < max_lines:
                if stop_event is not None and stop_event.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    item = chunks.get(
                        timeout=min(remaining, _LOG_STREAM_POLL_SECONDS)
                    )
                except queue.Empty:
                    continue
                if item is _LOG_STREAM_SENTINEL:
                    break
                total_bytes += len(item)
                if total_bytes > max_bytes:
                    break
                line = item.decode("utf-8", errors="replace").rstrip("\n")
                yield redact_log_line(line)
                yielded += 1
        finally:
            reader_stop.set()
            DockerService._close_log_iterator(log_iter)
            try:
                chunks.get_nowait()
            except queue.Empty:
                pass
            reader.join(timeout=_LOG_STREAM_JOIN_SECONDS)

    def stream_logs(
        self,
        service_name: str,
        tail: int = 100,
        max_lines: Optional[int] = None,
        max_seconds: Optional[float] = None,
        max_bytes: Optional[int] = None,
        *,
        slot_reserved: bool = False,
        stop_event: Optional[threading.Event] = None,
    ) -> Generator[str, None, None]:
        """Stream log lines from one of Gantry's own containers by exact name.

        The stream is capped by line count, bytes and duration (defaults from
        settings / GANTRY_DOCKER_LOG_MAX_LINES / GANTRY_DOCKER_LOG_MAX_BYTES /
        GANTRY_DOCKER_LOG_MAX_SECONDS), each with a hard ceiling. Lines are
        redacted (tokens, bearer values, password=) before they are yielded.
        Concurrent streams are limited to MAX_CONCURRENT_LOG_STREAMS.

        The duration deadline is enforced even when the container is quiet: a
        reader thread feeds a queue, and the consumer waits with a timeout so an
        idle stream still ends and releases its slot.

        Pass ``slot_reserved=True`` when the caller already holds a stream slot
        (for example the admin route, so it can return 503 before SSE headers).
        Pass ``stop_event`` to end the stream promptly on client disconnect.

        Raises:
            ServiceAccessDenied: when the container is not one of Gantry's own.
            DockerUnavailable: when the cap on concurrent streams is reached,
                or an inspect error occurs.
        """
        container = self.authorize(service_name)
        if container is None or not self.available:
            return
        tail = min(max(0, int(tail)), LOG_MAX_LINES_CEILING)
        max_lines, max_seconds, max_bytes = self._log_stream_limits(
            max_lines, max_seconds, max_bytes
        )
        if not slot_reserved and not try_acquire_log_stream_slot():
            raise DockerUnavailable("Too many log streams are already active")
        try:
            try:
                log_iter = container.logs(
                    stream=True, follow=True, tail=tail, timestamps=True
                )
            except Exception:
                logger.warning("Failed to stream logs for a container")
                return
            yield from self._iter_capped_log_lines(
                log_iter,
                max_lines,
                max_seconds,
                stop_event=stop_event,
                max_bytes=max_bytes,
            )
        except DockerUnavailable:
            raise
        except Exception:
            logger.warning("Failed to stream logs for a container")
        finally:
            if not slot_reserved:
                release_log_stream_slot()
