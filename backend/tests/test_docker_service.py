"""Tests for DockerService: explicit connection and Gantry-only container access.

The Docker client is mocked everywhere. Nothing here talks to a real Docker daemon.
"""

import threading
import time
from unittest.mock import MagicMock, patch

import docker
import pytest

from backend.config import Settings, _get_docker_log_max_lines, _get_docker_log_max_seconds
from backend.services.docker_service import (
    COMPOSE_PROJECT_LABEL,
    DockerNotConfigured,
    DockerService,
    DockerUnavailable,
    create_docker_client,
    is_protected_name,
    ServiceAccessDenied,
)

OWN = "nebulus-gantry-backend-1"
HOST = "unix:///tmp/test-docker.sock"
CREATE = "backend.services.docker_service.create_docker_client"


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_container(
    name: str,
    status: str = "running",
    short_id: str = "abc123",
    project: str | None = "nebulus-gantry",
):
    """Create a mock container object with a compose project label."""
    c = MagicMock()
    c.name = name
    c.status = status
    c.short_id = short_id
    c.labels = {COMPOSE_PROJECT_LABEL: project} if project else {}
    return c


def _service(client=None, **kwargs):
    """DockerService wired to a mock client and an explicit policy."""
    kwargs.setdefault("allowed_containers", [])
    kwargs.setdefault("allowed_projects", ["nebulus-gantry"])
    with patch(CREATE, return_value=client or MagicMock()):
        return DockerService(**kwargs)


# ── Explicit client configuration ────────────────────────────────────────────


class TestExplicitClient:
    """The Docker connection is explicit: no from_env(), no CLI-context fallback."""

    @patch("backend.services.docker_service.docker.DockerClient")
    def test_uses_explicit_base_url(self, mock_client_cls):
        create_docker_client(HOST)
        mock_client_cls.assert_called_once_with(base_url=HOST)

    @patch("backend.services.docker_service.docker.from_env")
    @patch("backend.services.docker_service.docker.DockerClient")
    def test_never_calls_from_env(self, mock_client_cls, mock_from_env):
        create_docker_client(HOST)
        mock_from_env.assert_not_called()

    @patch("backend.services.docker_service.docker.from_env")
    @patch("backend.services.docker_service.docker.DockerClient")
    def test_unset_host_fails_clearly_without_connecting(self, mock_client_cls, mock_from_env):
        with pytest.raises(DockerNotConfigured) as exc:
            create_docker_client("")
        assert "GANTRY_DOCKER_HOST" in str(exc.value)
        mock_client_cls.assert_not_called()
        mock_from_env.assert_not_called()

    @patch("backend.services.docker_service.docker.DockerClient")
    def test_host_without_scheme_is_rejected(self, mock_client_cls):
        with pytest.raises(DockerNotConfigured):
            create_docker_client("/var/run/docker.sock")
        mock_client_cls.assert_not_called()

    @patch("backend.services.docker_service.docker.DockerClient")
    @pytest.mark.parametrize(
        "url",
        [
            "tcp://docker-host.invalid:2375",
            "http://docker-host.invalid:2375",
            "https://docker-host.invalid:2376",
            "npipe:////./pipe/docker",
            "unix://relative.sock",
            "unix://",
        ],
    )
    def test_non_unix_scheme_is_rejected(self, mock_client_cls, url):
        with pytest.raises(DockerNotConfigured) as exc:
            create_docker_client(url)
        assert "unix://" in str(exc.value)
        mock_client_cls.assert_not_called()

    def test_docker_host_env_is_ignored(self, monkeypatch):
        monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/other.sock")
        monkeypatch.delenv("GANTRY_DOCKER_HOST", raising=False)
        from backend.config import _get_docker_host

        assert _get_docker_host() == ""

    def test_allowed_projects_default_is_empty(self, monkeypatch):
        monkeypatch.delenv("GANTRY_DOCKER_ALLOWED_PROJECTS", raising=False)
        from backend.config import _get_docker_allowed_projects

        assert _get_docker_allowed_projects() == []

    @patch("backend.services.docker_service.settings")
    @patch("backend.services.docker_service.docker.DockerClient")
    def test_default_host_comes_from_settings(self, mock_client_cls, mock_settings):
        mock_settings.docker_host = HOST
        create_docker_client()
        mock_client_cls.assert_called_once_with(base_url=HOST)

    @patch("backend.services.docker_service.docker.DockerClient")
    def test_service_available_with_explicit_host(self, mock_client_cls):
        svc = DockerService(docker_host=HOST, allowed_containers=[], allowed_projects=[])
        assert svc.available is True
        mock_client_cls.assert_called_once_with(base_url=HOST)

    @patch("backend.services.docker_service.docker.DockerClient")
    def test_service_disabled_with_reason_when_host_unset(self, mock_client_cls):
        svc = DockerService(docker_host="", allowed_containers=[], allowed_projects=[])
        assert svc.available is False
        assert svc.client is None
        assert "GANTRY_DOCKER_HOST" in svc.unavailable_reason
        mock_client_cls.assert_not_called()

    @patch(CREATE)
    def test_unavailable_when_docker_not_running(self, mock_create):
        mock_create.side_effect = Exception("Docker not found")
        svc = DockerService()
        assert svc.available is False
        assert svc.client is None


# ── Access policy ────────────────────────────────────────────────────────────


class TestProtectedNames:
    @pytest.mark.parametrize(
        "name", ["shared-neo4j", "shared-rag", "SHARED-neo4j", "/shared-rag", "shared-anything"]
    )
    def test_shared_names_are_protected(self, name):
        assert is_protected_name(name) is True

    @pytest.mark.parametrize("name", [OWN, "gantry-backend", "nebulus-shared", "unshared-x"])
    def test_other_names_are_not_protected(self, name):
        assert is_protected_name(name) is False


class TestAuthorize:
    def test_allowed_by_compose_project_label(self):
        client = MagicMock()
        container = _make_container(OWN)
        client.containers.get.return_value = container
        assert _service(client).authorize(OWN) is container

    def test_allowed_by_explicit_name(self):
        client = MagicMock()
        container = _make_container("gantry-extra", project=None)
        client.containers.get.return_value = container
        svc = _service(client, allowed_containers=["gantry-extra"], allowed_projects=[])
        assert svc.authorize("gantry-extra") is container

    @pytest.mark.parametrize("name", ["shared-neo4j", "shared-rag"])
    def test_shared_containers_are_denied_without_touching_docker(self, name):
        client = MagicMock()
        with pytest.raises(ServiceAccessDenied):
            _service(client).authorize(name)
        client.containers.get.assert_not_called()
        client.containers.list.assert_not_called()

    def test_shared_is_denied_even_when_allowlisted(self):
        client = MagicMock()
        svc = _service(client, allowed_containers=["shared-neo4j"])
        with pytest.raises(ServiceAccessDenied):
            svc.authorize("shared-neo4j")
        client.containers.get.assert_not_called()

    def test_shared_is_denied_even_with_gantry_project_label(self):
        client = MagicMock()
        client.containers.get.return_value = _make_container("shared-neo4j")
        # A name check that only trusted the label would let this through.
        with pytest.raises(ServiceAccessDenied):
            _service(client).authorize("shared-neo4j")

    def test_unknown_name_is_denied(self):
        client = MagicMock()
        client.containers.get.return_value = _make_container("postgres-db", project="other")
        with pytest.raises(ServiceAccessDenied):
            _service(client).authorize("postgres-db")

    def test_unknown_name_not_found_is_denied(self):
        client = MagicMock()
        client.containers.get.side_effect = docker.errors.NotFound("nope")
        with pytest.raises(ServiceAccessDenied):
            _service(client).authorize("whatever")

    def test_denied_with_no_policy_configured(self):
        client = MagicMock()
        svc = _service(client, allowed_containers=[], allowed_projects=[])
        with pytest.raises(ServiceAccessDenied):
            svc.authorize(OWN)
        client.containers.get.assert_not_called()

    def test_id_lookup_is_denied(self):
        """containers.get() accepts IDs; a hex ID that resolves to a shared container is denied."""
        client = MagicMock()
        client.containers.get.return_value = _make_container("shared-neo4j", short_id="deadbeef")
        with pytest.raises(ServiceAccessDenied):
            _service(client).authorize("deadbeef")

    @pytest.mark.parametrize(
        "name", ["", "../etc", "a b", "name;rm", ".*", "shared-neo4j\n", "x" * 200, None, 123]
    )
    def test_malformed_names_are_denied(self, name):
        client = MagicMock()
        with pytest.raises(ServiceAccessDenied):
            _service(client).authorize(name)
        client.containers.get.assert_not_called()

    def test_explicit_name_not_found_returns_none(self):
        client = MagicMock()
        client.containers.get.side_effect = docker.errors.NotFound("gone")
        svc = _service(client, allowed_containers=["gantry-extra"], allowed_projects=[])
        assert svc.authorize("gantry-extra") is None

    def test_inspect_error_raises_unavailable(self):
        client = MagicMock()
        client.containers.get.side_effect = Exception("daemon error")
        with pytest.raises(DockerUnavailable):
            _service(client).authorize(OWN)
        client.containers.list.assert_not_called()

    def test_empty_projects_do_not_allow_by_label(self):
        client = MagicMock()
        container = _make_container(OWN, project="nebulus-gantry")
        client.containers.get.return_value = container
        svc = _service(client, allowed_containers=[], allowed_projects=[])
        with pytest.raises(ServiceAccessDenied):
            svc.authorize(OWN)
        client.containers.get.assert_not_called()


# ── list_services ────────────────────────────────────────────────────────────


class TestListServices:
    def test_returns_only_gantry_containers(self):
        client = MagicMock()
        client.containers.list.return_value = [
            _make_container(OWN, "running", "abc123"),
            _make_container("nebulus-gantry-frontend-1", "exited", "def456"),
            _make_container("shared-neo4j", "running", "ghi789", project="nebulus-gantry"),
            _make_container("shared-rag", "running", "jkl012", project=None),
            _make_container("nebulus-chroma", "running", "mno345", project="other"),
            _make_container("postgres-db", "running", "pqr678", project=None),
        ]
        services = _service(client).list_services()
        assert {s["name"] for s in services} == {OWN, "nebulus-gantry-frontend-1"}

    def test_explicit_names_are_listed(self):
        client = MagicMock()
        client.containers.list.return_value = [
            _make_container("gantry-extra", project=None),
            _make_container("other", project=None),
        ]
        svc = _service(client, allowed_containers=["gantry-extra"], allowed_projects=[])
        assert [s["name"] for s in svc.list_services()] == ["gantry-extra"]

    def test_returns_correct_fields(self):
        client = MagicMock()
        client.containers.list.return_value = [_make_container(OWN, "running", "abc123")]
        assert _service(client).list_services() == [
            {"name": OWN, "status": "running", "container_id": "abc123"}
        ]

    def test_returns_empty_when_docker_unavailable(self):
        with patch(CREATE, side_effect=Exception("Docker not found")):
            assert DockerService().list_services() == []

    def test_returns_empty_on_list_exception(self):
        client = MagicMock()
        client.containers.list.side_effect = Exception("Connection refused")
        assert _service(client).list_services() == []

    def test_returns_empty_when_nothing_is_allowed(self):
        client = MagicMock()
        client.containers.list.return_value = [_make_container("postgres-db", project=None)]
        assert _service(client).list_services() == []


# ── restart_service ──────────────────────────────────────────────────────────


class TestRestartService:
    def test_restart_allowed_container(self):
        client = MagicMock()
        container = _make_container(OWN)
        client.containers.get.return_value = container
        assert _service(client).restart_service(OWN) is True
        container.restart.assert_called_once()
        client.containers.get.assert_called_once_with(OWN)

    def test_restart_shared_container_is_denied_and_never_restarted(self):
        client = MagicMock()
        container = _make_container("shared-neo4j")
        client.containers.get.return_value = container
        with pytest.raises(ServiceAccessDenied):
            _service(client).restart_service("shared-neo4j")
        container.restart.assert_not_called()
        client.containers.list.assert_not_called()

    def test_restart_unknown_container_is_denied_and_never_restarted(self):
        client = MagicMock()
        container = _make_container("postgres-db", project="other")
        client.containers.get.return_value = container
        with pytest.raises(ServiceAccessDenied):
            _service(client).restart_service("postgres-db")
        container.restart.assert_not_called()

    def test_restart_allowed_but_missing_returns_false(self):
        client = MagicMock()
        client.containers.get.side_effect = docker.errors.NotFound("gone")
        svc = _service(client, allowed_containers=["gantry-extra"])
        assert svc.restart_service("gantry-extra") is False

    def test_restart_raises_when_docker_unavailable(self):
        with patch(CREATE, side_effect=Exception("Docker not found")):
            with pytest.raises(DockerUnavailable):
                DockerService(allowed_containers=[OWN], allowed_projects=[]).restart_service(OWN)

    def test_restart_returns_false_on_exception(self):
        client = MagicMock()
        container = _make_container(OWN)
        container.restart.side_effect = Exception("Restart failed")
        client.containers.get.return_value = container
        assert _service(client).restart_service(OWN) is False


# ── stream_logs ─────────────────────────────────────────────────────────────


class TestStreamLogs:
    def test_stream_logs_returns_lines(self):
        client = MagicMock()
        container = _make_container(OWN)
        container.logs.return_value = [
            b"2026-02-03 INFO Starting server\n",
            b"2026-02-03 INFO Listening on :8000\n",
        ]
        client.containers.get.return_value = container
        lines = list(_service(client).stream_logs(OWN))
        assert len(lines) == 2
        assert "Starting server" in lines[0]
        container.logs.assert_called_once_with(stream=True, follow=True, tail=100, timestamps=True)

    def test_stream_logs_shared_container_is_denied_and_never_read(self):
        client = MagicMock()
        container = _make_container("shared-rag")
        client.containers.get.return_value = container
        with pytest.raises(ServiceAccessDenied):
            list(_service(client).stream_logs("shared-rag"))
        container.logs.assert_not_called()

    def test_stream_logs_unknown_container_is_denied_and_never_read(self):
        client = MagicMock()
        container = _make_container("postgres-db", project="other")
        client.containers.get.return_value = container
        with pytest.raises(ServiceAccessDenied):
            list(_service(client).stream_logs("postgres-db"))
        container.logs.assert_not_called()

    def test_stream_logs_allowed_but_missing_returns_empty(self):
        client = MagicMock()
        client.containers.get.side_effect = docker.errors.NotFound("gone")
        svc = _service(client, allowed_containers=["gantry-extra"])
        assert list(svc.stream_logs("gantry-extra")) == []

    def test_stream_logs_raises_when_docker_unavailable(self):
        with patch(CREATE, side_effect=Exception("Docker not available")):
            with pytest.raises(DockerUnavailable):
                list(DockerService(allowed_containers=[OWN], allowed_projects=[]).stream_logs(OWN))

    def test_stream_logs_respects_line_cap(self):
        client = MagicMock()
        container = _make_container(OWN)
        container.logs.return_value = [b"a\n", b"b\n", b"c\n", b"d\n"]
        client.containers.get.return_value = container
        lines = list(_service(client).stream_logs(OWN, max_lines=2, max_seconds=60))
        assert lines == ["a", "b"]

    def test_stream_logs_custom_tail(self):
        client = MagicMock()
        container = _make_container(OWN)
        container.logs.return_value = [b"line\n"]
        client.containers.get.return_value = container
        list(_service(client).stream_logs(OWN, tail=50))
        container.logs.assert_called_once_with(stream=True, follow=True, tail=50, timestamps=True)

    def test_stream_logs_handles_exception(self):
        client = MagicMock()
        container = _make_container(OWN)
        container.logs.side_effect = Exception("Connection lost")
        client.containers.get.return_value = container
        assert list(_service(client).stream_logs(OWN)) == []

    def test_stream_logs_idle_deadline_releases_slot(self):
        """Quiet streams must end at the deadline and free the concurrency slot.

        Three idle streams used to hold all slots forever (deadline only checked
        when a chunk arrived). After the deadline, a fourth stream must start.
        """
        client = MagicMock()
        container = _make_container(OWN)
        client.containers.get.return_value = container

        class IdleLogStream:
            """Blocks in __next__ until close() — no chunks ever arrive."""

            def __init__(self):
                self._closed = threading.Event()

            def __iter__(self):
                return self

            def __next__(self):
                # Wait until the producer is closed (or a long safety timeout).
                self._closed.wait(timeout=30)
                raise StopIteration

            def close(self):
                self._closed.set()

        idle_streams = []

        def make_idle(**_kwargs):
            stream = IdleLogStream()
            idle_streams.append(stream)
            return stream

        container.logs.side_effect = make_idle
        svc = _service(client)
        max_seconds = 1.0
        errors: list[BaseException] = []
        finished = threading.Event()

        def consume_idle():
            try:
                assert list(svc.stream_logs(OWN, max_lines=10, max_seconds=max_seconds)) == []
            except BaseException as exc:  # noqa: BLE001 — collect for main thread
                errors.append(exc)
            finally:
                finished.set()

        threads = [threading.Thread(target=consume_idle) for _ in range(3)]
        for t in threads:
            t.start()

        # Wait until all three slots are held (or fail fast if they already timed out).
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(idle_streams) < 3:
            time.sleep(0.02)
        assert len(idle_streams) == 3

        with pytest.raises(DockerUnavailable, match="Too many log streams"):
            list(svc.stream_logs(OWN, max_lines=10, max_seconds=max_seconds))

        for t in threads:
            t.join(timeout=max_seconds + 2.0)
            assert not t.is_alive(), "idle stream did not end at the deadline"
        assert errors == []

        # Slots freed: a fourth stream can start and yield lines.
        container.logs.side_effect = None
        container.logs.return_value = [b"after-idle\n"]
        assert list(svc.stream_logs(OWN, max_lines=10, max_seconds=5)) == ["after-idle"]

    def test_stream_logs_stop_event_ends_idle_stream_promptly(self):
        """stop_event must end a quiet stream without waiting for max_seconds."""
        client = MagicMock()
        container = _make_container(OWN)
        client.containers.get.return_value = container

        class IdleLogStream:
            def __init__(self):
                self._closed = threading.Event()

            def __iter__(self):
                return self

            def __next__(self):
                self._closed.wait(timeout=30)
                raise StopIteration

            def close(self):
                self._closed.set()

        container.logs.return_value = IdleLogStream()
        svc = _service(client)
        stop_event = threading.Event()

        def consume():
            return list(
                svc.stream_logs(
                    OWN, max_lines=10, max_seconds=60, stop_event=stop_event
                )
            )

        thread = threading.Thread(target=consume)
        thread.start()
        time.sleep(0.1)
        t0 = time.monotonic()
        stop_event.set()
        thread.join(timeout=2.0)
        elapsed = time.monotonic() - t0
        assert not thread.is_alive()
        assert elapsed < 2.0


# ── Log stream config ────────────────────────────────────────────────────────


class TestDockerLogStreamConfig:
    def test_log_max_lines_defaults(self, monkeypatch):
        monkeypatch.delenv("GANTRY_DOCKER_LOG_MAX_LINES", raising=False)
        assert _get_docker_log_max_lines() == 1000

    def test_log_max_seconds_defaults(self, monkeypatch):
        monkeypatch.delenv("GANTRY_DOCKER_LOG_MAX_SECONDS", raising=False)
        assert _get_docker_log_max_seconds() == 60.0

    def test_non_numeric_log_max_lines_fails_at_config_time(self, monkeypatch):
        monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_LINES", "plenty")
        with pytest.raises(ValueError, match="GANTRY_DOCKER_LOG_MAX_LINES"):
            _get_docker_log_max_lines()
        with pytest.raises(ValueError, match="GANTRY_DOCKER_LOG_MAX_LINES"):
            Settings()

    def test_non_numeric_log_max_seconds_fails_at_config_time(self, monkeypatch):
        monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_SECONDS", "soon")
        with pytest.raises(ValueError, match="GANTRY_DOCKER_LOG_MAX_SECONDS"):
            _get_docker_log_max_seconds()
        with pytest.raises(ValueError, match="GANTRY_DOCKER_LOG_MAX_SECONDS"):
            Settings()

    def test_non_finite_log_max_seconds_fails_at_config_time(self, monkeypatch):
        for raw in ("inf", "Infinity", "-inf", "nan", "1e400"):
            monkeypatch.setenv("GANTRY_DOCKER_LOG_MAX_SECONDS", raw)
            with pytest.raises(ValueError, match="GANTRY_DOCKER_LOG_MAX_SECONDS"):
                _get_docker_log_max_seconds()
