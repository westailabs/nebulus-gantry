"""Local vision client for screenshots, photos, and scanned PDF pages.

Calls Ollama's native ``/api/generate`` endpoint with a base64 image. Chat
itself stays on the text-only model configured by ``NEBULUS_LLM_URL``.
"""
from __future__ import annotations

import base64
import ipaddress
import logging
import os
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)


DEFAULT_VISION_URL = "http://localhost:11434"
DEFAULT_VISION_MODEL = "gemma4:26b"
DEFAULT_VISION_TIMEOUT = 180
DEFAULT_VISION_MAX_PAGES = 20

VISION_PROMPT = (
    "Describe this image in detail and transcribe any readable text. "
    "Return plain text only."
)


class VisionError(Exception):
    """Vision extraction failed with a user-facing message."""


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        logger.warning("%s is not an integer; using default %s.", name, default)
        return default
    return max(minimum, value)


def _allowed_vision_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    if host in {"localhost", "ollama"}:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_unspecified or address.is_link_local:
        return False
    return bool(address.is_loopback or address.is_private)


def validate_vision_url(url: str) -> str:
    """Allow only loopback, ollama, or private vision hosts."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise VisionError("Vision URL must use HTTP on a local or private host.")
    if parsed.username or parsed.password:
        raise VisionError("Vision URL must not include credentials.")
    if not _allowed_vision_host(parsed.hostname or ""):
        raise VisionError(
            "Vision URL must point at loopback, ollama, or a private host."
        )
    return url


def vision_settings() -> dict:
    """Return vision URL, model, timeout seconds, and PDF page cap."""
    url = (os.getenv("NEBULUS_VISION_URL") or DEFAULT_VISION_URL).strip().rstrip("/")
    url = url.removesuffix("/v1")
    model = (os.getenv("NEBULUS_VISION_MODEL") or DEFAULT_VISION_MODEL).strip()
    return {
        "url": url or DEFAULT_VISION_URL,
        "model": model or DEFAULT_VISION_MODEL,
        "timeout": _int_env("NEBULUS_VISION_TIMEOUT", DEFAULT_VISION_TIMEOUT, minimum=30),
        "max_pages": _int_env(
            "NEBULUS_VISION_MAX_PAGES", DEFAULT_VISION_MAX_PAGES, minimum=1
        ),
    }


def describe_image(image_bytes: bytes, mime: str = "image/png") -> str:
    """Turn an image into text with the local vision model.

    Args:
        image_bytes: Encoded image bytes (PNG preferred).
        mime: MIME type recorded for logging; the payload is always base64.

    Returns:
        Model text describing the image and any readable text.

    Raises:
        VisionError: If the model is unreachable, times out, or returns no text.
    """
    del mime  # The native Ollama payload only needs base64 image bytes.
    settings = vision_settings()
    validate_vision_url(settings["url"])
    endpoint = f"{settings['url']}/api/generate"
    payload = {
        "model": settings["model"],
        "prompt": VISION_PROMPT,
        "images": [base64.b64encode(image_bytes).decode("ascii")],
        "stream": False,
    }
    timeout = httpx.Timeout(settings["timeout"], connect=10.0)
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.post(endpoint, json=payload)
    except httpx.TimeoutException as exc:
        raise VisionError(
            f"Vision model timed out after {settings['timeout']} seconds. "
            "The model loads on demand and a cold start can take about 30 seconds; "
            "try again or raise NEBULUS_VISION_TIMEOUT."
        ) from exc
    except httpx.RequestError as exc:
        raise VisionError(
            "Vision model is unreachable at the configured URL. "
            "Start the local Ollama vision model and check NEBULUS_VISION_URL."
        ) from exc

    if response.status_code == 404:
        raise VisionError(
            f"Vision model '{settings['model']}' was not found. "
            "Pull it on the local Ollama server or set NEBULUS_VISION_MODEL."
        )
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise VisionError(
            f"Vision model request failed with HTTP {response.status_code}."
        ) from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise VisionError("Vision model returned a response that was not JSON.") from exc

    text = (data.get("response") or "").strip()
    if not text:
        raise VisionError("Vision model returned no description or readable text.")
    return text
