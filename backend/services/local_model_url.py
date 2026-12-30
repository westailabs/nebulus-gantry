"""Shared allowlist for local Ollama / OpenAI-compatible model URLs.

Used by the vision client and the local coding-agent adapter. Hosts must be
loopback, the hostname ``ollama``, or a private address. Unspecified,
link-local, multicast, and reserved addresses are refused, including IPv4
addresses wrapped as IPv4-mapped IPv6.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

_ALLOWED_HOSTNAMES = frozenset({"localhost", "ollama"})
_THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")


class LocalModelUrlError(ValueError):
    """The model URL is not on a local or private host."""


def _normalize_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address):
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped if mapped is not None else address


def allowed_local_model_host(hostname: str) -> bool:
    """True when ``hostname`` is loopback, ``ollama``, or a private address."""
    host = (hostname or "").strip().lower().rstrip(".")
    if host in _ALLOWED_HOSTNAMES:
        return True
    try:
        address = _normalize_address(ipaddress.ip_address(host))
    except ValueError:
        return False
    if address.is_unspecified or address.is_link_local or address.is_multicast:
        return False
    if address.version == 4 and address in _THIS_NETWORK:
        return False
    # IPv6 loopback (::1) is reserved in ipaddress; still allow loopback.
    if address.is_reserved and not address.is_loopback:
        return False
    return bool(address.is_loopback or address.is_private)


def validate_local_model_url(url: str) -> str:
    """Allow only HTTP(S) URLs on loopback, ollama, or a private host."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise LocalModelUrlError("Model URL must use HTTP on a local or private host.")
    if parsed.username or parsed.password:
        raise LocalModelUrlError("Model URL must not include credentials.")
    if not allowed_local_model_host(parsed.hostname or ""):
        raise LocalModelUrlError(
            "Model URL must point at loopback, ollama, or a private host."
        )
    return url
