"""Tests for the local Ollama vision client."""
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import httpx  # noqa: E402
import pytest  # noqa: E402

from backend.services.vision_service import (  # noqa: E402
    VisionError,
    describe_image,
    vision_settings,
)


def test_vision_settings_defaults(monkeypatch):
    monkeypatch.delenv("NEBULUS_VISION_URL", raising=False)
    monkeypatch.delenv("NEBULUS_VISION_MODEL", raising=False)
    monkeypatch.delenv("NEBULUS_VISION_TIMEOUT", raising=False)
    monkeypatch.delenv("NEBULUS_VISION_MAX_PAGES", raising=False)
    settings = vision_settings()
    assert settings["url"] == "http://localhost:11434"
    assert settings["model"] == "gemma4:26b"
    assert settings["timeout"] >= 120
    assert settings["max_pages"] >= 1


def test_describe_image_posts_ollama_generate(monkeypatch):
    monkeypatch.setenv("NEBULUS_VISION_URL", "http://localhost:11434")
    monkeypatch.setenv("NEBULUS_VISION_MODEL", "gemma4:26b")
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"response": "A red square. Text: none"}
    response.raise_for_status = MagicMock()

    with patch("backend.services.vision_service.httpx.Client") as client_cls:
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.return_value = response
        client_cls.return_value = client
        text = describe_image(b"\x89PNG\r\n\x1a\n" + b"fake")

    assert "red square" in text
    args, kwargs = client.post.call_args
    assert args[0].endswith("/api/generate")
    payload = kwargs["json"]
    assert payload["model"] == "gemma4:26b"
    assert payload["images"]
    assert payload["stream"] is False
    assert client_cls.call_args.kwargs.get("trust_env") is False


def test_describe_image_unreachable_is_explicit(monkeypatch):
    monkeypatch.setenv("NEBULUS_VISION_URL", "http://localhost:11434")
    with patch("backend.services.vision_service.httpx.Client") as client_cls:
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = httpx.ConnectError("connection refused")
        client_cls.return_value = client
        with pytest.raises(VisionError, match="unreachable"):
            describe_image(b"png-bytes")


def test_describe_image_timeout_is_explicit(monkeypatch):
    monkeypatch.setenv("NEBULUS_VISION_TIMEOUT", "180")
    with patch("backend.services.vision_service.httpx.Client") as client_cls:
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = httpx.TimeoutException("timed out")
        client_cls.return_value = client
        with pytest.raises(VisionError, match="timed out"):
            describe_image(b"png-bytes")


def test_vision_url_rejects_public_host(monkeypatch):
    monkeypatch.setenv("NEBULUS_VISION_URL", "http://example.com:11434")
    with pytest.raises(VisionError, match="loopback, ollama, or a private host"):
        describe_image(b"png-bytes")


def test_vision_url_allows_ollama_and_private_hosts(monkeypatch):
    from backend.services.vision_service import validate_vision_url

    assert validate_vision_url("http://ollama:11434") == "http://ollama:11434"
    assert validate_vision_url("http://192.168.1.20:11434").startswith("http://192.168.")
    assert validate_vision_url("http://localhost:11434").startswith("http://localhost")


def test_vision_url_rejects_unspecified_and_link_local_hosts():
    from backend.services.vision_service import validate_vision_url

    with pytest.raises(VisionError, match="loopback, ollama, or a private host"):
        validate_vision_url("http://0.0.0.0:11434")
    with pytest.raises(VisionError, match="loopback, ollama, or a private host"):
        validate_vision_url("http://169.254.1.20:11434")


@pytest.mark.parametrize(
    "url",
    [
        "http://[::]:11434",
        "http://169.254.169.254:11434",
        "http://[fe80::1]:11434",
        "http://224.0.0.1:11434",
        "http://240.0.0.1:11434",
        "http://[::ffff:169.254.169.254]:11434",
        "http://[::ffff:8.8.8.8]:11434",
        "http://0.1.2.3:11434",
    ],
)
def test_vision_url_rejects_mapped_multicast_and_reserved_hosts(url):
    from backend.services.vision_service import validate_vision_url

    with pytest.raises(VisionError, match="loopback, ollama, or a private host"):
        validate_vision_url(url)
