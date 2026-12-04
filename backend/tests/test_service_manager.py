"""Tests for ServiceManager with mocked Docker and adapter backends."""

from unittest.mock import MagicMock, patch

import pytest

from backend.services.docker_service import DockerNotConfigured, ServiceAccessDenied
from backend.services.service_manager import ServiceManager


def _make_docker_available(mock_from_env):
    """Set up mock Docker client that reports as available."""
    mock_client = MagicMock()
    mock_from_env.return_value = mock_client
    return mock_client


def _make_docker_unavailable(mock_from_env):
    """Set up mock Docker client that reports as unavailable."""
    mock_from_env.side_effect = Exception("Docker not found")


# ── backend_type and available ──────────────────────────────────────────────


class TestServiceManagerBackendType:
    """Test ServiceManager.backend_type and .available properties."""

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_docker_backend(self, mock_adapter, mock_from_env):
        _make_docker_available(mock_from_env)
        sm = ServiceManager()
        assert sm.backend_type == "docker"
        assert sm.available is True

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter")
    def test_adapter_does_not_make_service_management_available(
        self, mock_adapter, mock_from_env
    ):
        _make_docker_unavailable(mock_from_env)
        adapter = MagicMock()
        adapter.services = [{"name": "all"}]
        adapter.restart_services.return_value = True
        adapter.get_logs = MagicMock()
        mock_adapter.return_value = adapter
        sm = ServiceManager()
        assert sm.backend_type == "none"
        assert sm.available is False
        adapter.restart_services.assert_not_called()
        adapter.get_logs.assert_not_called()

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_none_backend(self, mock_adapter, mock_from_env):
        _make_docker_unavailable(mock_from_env)
        sm = ServiceManager()
        assert sm.backend_type == "none"
        assert sm.available is False


# ── list_services ───────────────────────────────────────────────────────────


class TestServiceManagerListServices:
    """Test ServiceManager.list_services delegation."""

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_delegates_to_docker(self, mock_adapter, mock_from_env, monkeypatch):
        monkeypatch.setattr(
            "backend.services.docker_service.settings.docker_allowed_containers",
            ["nebulus-gantry-backend-1"],
        )
        monkeypatch.setattr(
            "backend.services.docker_service.settings.docker_allowed_projects",
            [],
        )
        mock_client = _make_docker_available(mock_from_env)
        mock_client.containers.list.return_value = [
            _make_container("nebulus-gantry-backend-1", "running", "abc123"),
            _make_container("shared-neo4j", "running", "def456"),
        ]
        sm = ServiceManager()
        services = sm.list_services()
        assert len(services) == 1
        assert services[0]["name"] == "nebulus-gantry-backend-1"

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter")
    def test_list_does_not_fall_back_to_adapter(self, mock_adapter, mock_from_env):
        _make_docker_unavailable(mock_from_env)
        adapter = MagicMock()
        adapter.services = [
            {"name": "mlx-server", "status": "online", "id": "pm2-1"},
        ]
        adapter.restart_services.return_value = True
        adapter.get_logs = MagicMock()
        mock_adapter.return_value = adapter
        sm = ServiceManager()
        with pytest.raises(DockerNotConfigured):
            sm.list_services()
        adapter.restart_services.assert_not_called()
        adapter.get_logs.assert_not_called()

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_returns_empty_when_nothing_available(self, mock_adapter, mock_from_env):
        _make_docker_unavailable(mock_from_env)
        sm = ServiceManager()
        with pytest.raises(DockerNotConfigured):
            sm.list_services()


# ── restart_service ─────────────────────────────────────────────────────────


class TestServiceManagerRestart:
    """Test ServiceManager.restart_service delegation."""

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_delegates_restart_to_docker(self, mock_adapter, mock_from_env, monkeypatch):
        monkeypatch.setattr(
            "backend.services.docker_service.settings.docker_allowed_containers",
            ["nebulus-gantry-backend-1"],
        )
        monkeypatch.setattr(
            "backend.services.docker_service.settings.docker_allowed_projects",
            [],
        )
        mock_client = _make_docker_available(mock_from_env)
        container = _make_container("nebulus-gantry-backend-1")
        mock_client.containers.get.return_value = container
        sm = ServiceManager()
        assert sm.restart_service("nebulus-gantry-backend-1") is True

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter")
    def test_restart_does_not_fall_back_to_adapter(self, mock_adapter, mock_from_env):
        _make_docker_unavailable(mock_from_env)
        adapter = MagicMock()
        adapter.restart_services.return_value = True
        adapter.get_logs = MagicMock()
        mock_adapter.return_value = adapter
        sm = ServiceManager()
        with pytest.raises(DockerNotConfigured):
            sm.restart_service("mlx-server")
        adapter.restart_services.assert_not_called()
        adapter.get_logs.assert_not_called()

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_returns_false_when_nothing_available(self, mock_adapter, mock_from_env):
        _make_docker_unavailable(mock_from_env)
        sm = ServiceManager()
        with pytest.raises(DockerNotConfigured):
            sm.restart_service("anything")


# ── stream_logs ─────────────────────────────────────────────────────────────


class TestServiceManagerStreamLogs:
    """Test ServiceManager.stream_logs delegation."""

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_streams_from_docker(self, mock_adapter, mock_from_env, monkeypatch):
        monkeypatch.setattr(
            "backend.services.docker_service.settings.docker_allowed_containers",
            ["nebulus-gantry-backend-1"],
        )
        monkeypatch.setattr(
            "backend.services.docker_service.settings.docker_allowed_projects",
            [],
        )
        mock_client = _make_docker_available(mock_from_env)
        container = _make_container("nebulus-gantry-backend-1")
        container.logs.return_value = [b"log line 1\n", b"log line 2\n"]
        mock_client.containers.get.return_value = container
        sm = ServiceManager()
        lines = list(sm.stream_logs("nebulus-gantry-backend-1"))
        assert len(lines) == 2

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_yields_nothing_without_docker(self, mock_adapter, mock_from_env):
        _make_docker_unavailable(mock_from_env)
        sm = ServiceManager()
        with pytest.raises(DockerNotConfigured):
            list(sm.stream_logs("anything"))


# ── access control ──────────────────────────────────────────────────────────


class TestServiceManagerAccess:
    """Shared LTM containers and unknown names are denied, with the adapter off too."""

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_restart_shared_denied_and_not_restarted(self, mock_adapter, mock_create):
        mock_client = _make_docker_available(mock_create)
        shared = _make_container("shared-neo4j")
        mock_client.containers.get.return_value = shared
        sm = ServiceManager()
        with pytest.raises(ServiceAccessDenied):
            sm.restart_service("shared-neo4j")
        shared.restart.assert_not_called()

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_logs_shared_denied(self, mock_adapter, mock_create):
        mock_client = _make_docker_available(mock_create)
        shared = _make_container("shared-rag")
        mock_client.containers.get.return_value = shared
        sm = ServiceManager()
        with pytest.raises(ServiceAccessDenied):
            list(sm.stream_logs("shared-rag"))
        shared.logs.assert_not_called()

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_authorize_unknown_denied(self, mock_adapter, mock_create):
        mock_client = _make_docker_available(mock_create)
        mock_client.containers.get.return_value = _make_container("postgres-db", project="other")
        with pytest.raises(ServiceAccessDenied):
            ServiceManager().authorize("postgres-db")

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter")
    def test_adapter_path_still_denies_shared(self, mock_adapter, mock_create):
        _make_docker_unavailable(mock_create)
        adapter = MagicMock()
        adapter.restart_services.return_value = True
        mock_adapter.return_value = adapter
        sm = ServiceManager()
        with pytest.raises(ServiceAccessDenied):
            sm.restart_service("shared-neo4j")
        adapter.restart_services.assert_not_called()

    @patch("backend.services.docker_service.create_docker_client")
    @patch("backend.services.service_manager._load_adapter", return_value=None)
    def test_unavailable_reason_when_docker_not_configured(self, mock_adapter, mock_create):
        from backend.services.docker_service import DockerNotConfigured

        mock_create.side_effect = DockerNotConfigured("set GANTRY_DOCKER_HOST")
        sm = ServiceManager()
        assert sm.available is False
        assert "GANTRY_DOCKER_HOST" in sm.unavailable_reason


# ── helpers ─────────────────────────────────────────────────────────────────


def _make_container(name, status="running", short_id="abc123", project="nebulus-gantry"):
    c = MagicMock()
    c.name = name
    c.labels = {"com.docker.compose.project": project}
    c.status = status
    c.short_id = short_id
    return c
