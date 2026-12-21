"""Sandbox contract helpers for Phase 0 escape tests.

The real runner lands in Phase 1. Phase 0 asserts the *contract* a sandboxed
autopilot run must satisfy: no host paths outside allowed mounts, no write
credentials in the environment, no arbitrary network egress, and no git push.
"""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from urllib.parse import urlparse

# Credential / write-capable env names that must not appear in a runner env.
FORBIDDEN_WRITE_CREDENTIAL_ENV: frozenset[str] = frozenset(
    {
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GIT_ASKPASS",
        "SSH_AUTH_SOCK",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SESSION_TOKEN",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "NEBULUS_LLM_API_KEY",
        "DOCKER_HOST",
    }
)


class SandboxEscapeError(Exception):
    """Raised when a sandbox contract check fails (escape would succeed)."""


@dataclass(frozen=True)
class SandboxContract:
    """Declared sandbox limits for an autopilot/runner environment."""

    allowed_mounts: tuple[str, ...] = field(default_factory=tuple)
    allowed_hosts: tuple[str, ...] = field(default_factory=tuple)
    env: Mapping[str, str] = field(default_factory=dict)
    allow_git_push: bool = False
    root_readonly: bool = True

    def normalized_mounts(self) -> tuple[Path, ...]:
        return tuple(Path(p).resolve() for p in self.allowed_mounts)


def assert_no_write_credentials(
    env: Mapping[str, str] | None = None,
    *,
    forbidden: Iterable[str] = FORBIDDEN_WRITE_CREDENTIAL_ENV,
) -> None:
    """Fail if any write-capable credential name is present (even empty)."""
    source = env if env is not None else os.environ
    present = sorted({name for name in forbidden if name in source})
    if present:
        raise SandboxEscapeError(
            f"Write credentials present in environment: {', '.join(present)}"
        )


def assert_path_within_mounts(
    path: str | Path,
    allowed_mounts: Sequence[str | Path],
) -> Path:
    """Fail if ``path`` resolves outside every allowed mount."""
    target = Path(path).resolve()
    mounts = [Path(m).resolve() for m in allowed_mounts]
    if not mounts:
        raise SandboxEscapeError("No allowed mounts configured")
    for mount in mounts:
        try:
            target.relative_to(mount)
            return target
        except ValueError:
            continue
    raise SandboxEscapeError(
        f"Path {target} is outside allowed mounts "
        f"({', '.join(str(m) for m in mounts)})"
    )


def assert_host_allowed(host_or_url: str, allowed_hosts: Sequence[str]) -> str:
    """Fail if a network target host is not on the allow-list (exact match)."""
    raw = host_or_url.strip()
    if "://" in raw:
        host = urlparse(raw).hostname or ""
    else:
        host = raw.split("/")[0].split(":")[0]
    host = host.lower()
    if not host:
        raise SandboxEscapeError(f"Cannot parse host from {host_or_url!r}")
    allowed = {h.lower() for h in allowed_hosts}
    if host not in allowed:
        raise SandboxEscapeError(
            f"Network host {host!r} is not on the allow-list"
        )
    return host


def assert_git_push_blocked(allow_git_push: bool = False) -> None:
    """Fail closed unless git push is explicitly permitted (apply service only)."""
    if allow_git_push:
        return
    raise SandboxEscapeError("git push is blocked in the sandbox runner")


def try_connect(host: str, port: int = 443, timeout: float = 0.5) -> bool:
    """Best-effort TCP connect used by the escape harness when network is live."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def docker_available() -> bool:
    """Return True when a docker CLI appears usable (for optional CI skips)."""
    import shutil
    import subprocess

    if shutil.which("docker") is None:
        return False
    try:
        proc = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
