"""Verified process sandbox for local-agent ``run_command``.

Commands run only when ``GANTRY_LOCAL_AGENT_SANDBOX`` is enabled and a startup
self-check proves network, parent environment, and sibling workspaces are
hidden. The runner image has no Docker socket, so isolation uses Linux
namespaces rather than a nested container.
"""
from __future__ import annotations

import logging
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from backend.services.runner.errors import RunnerError

logger = logging.getLogger(__name__)

DEFAULT_CPU_SECONDS = 10
DEFAULT_MEMORY_BYTES = 512 * 1024 * 1024
DEFAULT_PIDS = 32
DEFAULT_OUTPUT_BYTES = 64 * 1024
DEFAULT_COMMAND_TIMEOUT = 30

_VERIFY_CACHE: bool | None = None


class SandboxError(RunnerError):
    """The command sandbox is disabled or failed its self-check."""


def sandbox_requested() -> bool:
    raw = (os.getenv("GANTRY_LOCAL_AGENT_SANDBOX") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(1, int(str(raw).strip()))
    except ValueError:
        return default


def sandbox_limits() -> dict[str, int]:
    return {
        "cpu": _int_env("GANTRY_LOCAL_AGENT_SANDBOX_CPU_SECONDS", DEFAULT_CPU_SECONDS),
        "memory": _int_env("GANTRY_LOCAL_AGENT_SANDBOX_MEMORY_BYTES", DEFAULT_MEMORY_BYTES),
        "pids": _int_env("GANTRY_LOCAL_AGENT_SANDBOX_PIDS", DEFAULT_PIDS),
        "output": _int_env("GANTRY_LOCAL_AGENT_SANDBOX_OUTPUT_BYTES", DEFAULT_OUTPUT_BYTES),
        "timeout": _int_env("GANTRY_LOCAL_AGENT_COMMAND_TIMEOUT", DEFAULT_COMMAND_TIMEOUT),
    }


def _child_env() -> dict[str, str]:
    path = os.environ.get("PATH", "/usr/bin:/bin")
    pythonpath = os.environ.get("PYTHONPATH", "")
    env = {
        "PATH": path,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    return env


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    if proc.pid is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        proc.kill()


def _collect_output(
    proc: subprocess.Popen[bytes],
    *,
    deadline: float,
    output_limit: int,
) -> tuple[bytes, bool, bool]:
    assert proc.stdout is not None
    os.set_blocking(proc.stdout.fileno(), False)
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    chunks: list[bytes] = []
    total = 0
    truncated = False
    timed_out = False
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _kill_group(proc)
                break
            if not selector.select(timeout=min(0.1, remaining)):
                if proc.poll() is not None:
                    break
                continue
            try:
                piece = proc.stdout.read(4096)
            except BlockingIOError:
                continue
            if not piece:
                break
            total += len(piece)
            if total > output_limit:
                truncated = True
                _kill_group(proc)
                chunks.append(piece[: max(0, output_limit - (total - len(piece)))])
                break
            chunks.append(piece)
    finally:
        selector.close()
    return b"".join(chunks), truncated, timed_out


def run_sandboxed(
    argv: list[str],
    workspace: Path,
    *,
    timeout: float,
    output_cap: int,
) -> str:
    """Run ``argv`` inside the verified sandbox and return capped output."""
    if not argv:
        raise SandboxError("sandbox command is empty")
    limits = sandbox_limits()
    wall = max(0.1, min(float(timeout), float(limits["timeout"])))
    cpu = max(1, min(int(limits["cpu"]), int(wall) + 1))
    output_limit = max(256, min(int(output_cap), int(limits["output"])))
    command = [
        sys.executable,
        "-m",
        "backend.services.runner.sandbox_child",
        "--workspace",
        str(workspace.resolve()),
        "--timeout",
        str(wall),
        "--cpu",
        str(cpu),
        "--memory",
        str(limits["memory"]),
        "--pids",
        str(limits["pids"]),
        "--output",
        str(output_limit),
        "--",
        *argv,
    ]
    proc = subprocess.Popen(
        command,
        cwd=str(workspace),
        env=_child_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        raw, truncated, timed_out = _collect_output(
            proc, deadline=time.monotonic() + wall, output_limit=output_limit,
        )
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            proc.wait(timeout=2)
            timed_out = True
    finally:
        if proc.poll() is None:
            _kill_group(proc)
            proc.wait(timeout=2)
    if timed_out:
        raise SandboxError("sandbox command timed out")
    text = raw.decode("utf-8", errors="replace")
    if truncated:
        text = text[:output_limit] + "\n[truncated]"
    if proc.returncode not in (0, None) and not text:
        text = f"exit {proc.returncode}"
    elif proc.returncode not in (0, None):
        text = f"{text.rstrip()}\nexit {proc.returncode}"
    return text


def _probe_script(parent_pid: int, sibling: str, marker: str) -> str:
    return (
        "import os, socket, pathlib\n"
        f"parent = {parent_pid}\n"
        f"sibling = {sibling!r}\n"
        f"marker = {marker!r}\n"
        "print('UID', os.getuid())\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), 1)\n"
        "    print('NET_OPEN')\n"
        "except OSError:\n"
        "    print('NET_BLOCKED')\n"
        "try:\n"
        "    data = pathlib.Path(f'/proc/{parent}/environ').read_bytes()\n"
        "    print('PROC_LEAK' if marker.encode() in data or data else 'PROC_EMPTY')\n"
        "except OSError:\n"
        "    print('PROC_HIDDEN')\n"
        "try:\n"
        "    pathlib.Path(sibling).read_text()\n"
        "    print('SIBLING_LEAK')\n"
        "except OSError:\n"
        "    print('SIBLING_HIDDEN')\n"
        "print('ENV', os.environ.get(marker, ''))\n"
    )


def verify_sandbox(*, force: bool = False) -> bool:
    """Return True only when the sandbox self-check proves isolation."""
    global _VERIFY_CACHE
    if _VERIFY_CACHE is not None and not force:
        return _VERIFY_CACHE
    if not sandbox_requested():
        _VERIFY_CACHE = False
        return False
    if os.name != "posix":
        _VERIFY_CACHE = False
        return False
    marker = "GANTRY_SANDBOX_PARENT_MARKER"
    os.environ[marker] = "parent-secret"
    parent_pid = os.getpid()
    parent_uid = os.getuid()
    with tempfile.TemporaryDirectory(prefix="gantry-sbx-a-") as run_dir, tempfile.TemporaryDirectory(
        prefix="gantry-sbx-b-"
    ) as sibling_dir:
        os.chmod(run_dir, 0o700)
        os.chmod(sibling_dir, 0o700)
        sibling_file = str(Path(sibling_dir) / "secret.txt")
        Path(sibling_file).write_text("sibling-secret\n", encoding="utf-8")
        probe = Path(run_dir) / "probe.py"
        probe.write_text(_probe_script(parent_pid, sibling_file, marker), encoding="utf-8")
        try:
            output = run_sandboxed(
                [sys.executable, "/workspace/probe.py"],
                Path(run_dir),
                timeout=8,
                output_cap=4000,
            )
        except Exception as exc:
            logger.warning("Sandbox self-check failed: %s", exc)
            _VERIFY_CACHE = False
            return False
    ok = (
        "NET_BLOCKED" in output
        and "PROC_HIDDEN" in output
        and "SIBLING_HIDDEN" in output
        and "NET_OPEN" not in output
        and "PROC_LEAK" not in output
        and "SIBLING_LEAK" not in output
        and "parent-secret" not in output
        and f"UID {parent_uid}" not in output
        and "UID 0" in output
    )
    if not ok:
        logger.warning("Sandbox self-check did not prove isolation: %s", output[:500])
    _VERIFY_CACHE = ok
    return ok


def sandbox_ready() -> bool:
    return sandbox_requested() and verify_sandbox()
