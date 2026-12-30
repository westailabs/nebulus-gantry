"""Command sandbox isolation, caps, and self-check."""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.local_model_url import allowed_local_model_host  # noqa: E402
from backend.services.runner.diffs import diff_paths, sensitive_diff_paths  # noqa: E402
from backend.services.runner.errors import InvalidDiffError, RunnerError  # noqa: E402
from backend.services.runner.local_tools import (  # noqa: E402
    LocalToolRuntime,
    offered_tool_names,
    parse_command,
    validate_command_argv,
)
from backend.services.runner.local_workspace import read_regular_bytes  # noqa: E402
from backend.services.runner.sandbox import (  # noqa: E402
    run_sandboxed,
    sandbox_ready,
    verify_sandbox,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="sandbox requires POSIX namespaces")


@pytest.fixture
def sandbox_on(monkeypatch):
    monkeypatch.setenv("GANTRY_LOCAL_AGENT_SANDBOX", "1")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    from backend.services.runner import sandbox as sandbox_mod

    sandbox_mod._VERIFY_CACHE = None
    ready = verify_sandbox(force=True)
    if not ready:
        pytest.skip("sandbox self-check failed on this host")
    yield
    sandbox_mod._VERIFY_CACHE = None


def test_sandbox_off_by_default(monkeypatch):
    monkeypatch.delenv("GANTRY_LOCAL_AGENT_SANDBOX", raising=False)
    from backend.services.runner import sandbox as sandbox_mod

    sandbox_mod._VERIFY_CACHE = None
    assert sandbox_ready() is False
    assert "run_command" not in offered_tool_names()


def test_run_command_hidden_until_self_check(sandbox_on):
    assert sandbox_ready() is True
    assert "run_command" in offered_tool_names()


def test_sandbox_runs_python_in_workspace(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('workspace-ok')\n", encoding="utf-8")
    output = run_sandboxed(
        [sys.executable, "hello.py"],
        workspace,
        timeout=8,
        output_cap=2000,
    )
    assert "workspace-ok" in output


def test_sandbox_blocks_network(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "net.py").write_text(
        "import socket\n"
        "socket.create_connection(('1.1.1.1', 53), 1)\n",
        encoding="utf-8",
    )
    output = run_sandboxed(
        [sys.executable, "net.py"],
        workspace,
        timeout=8,
        output_cap=2000,
    )
    assert "exit " in output


def test_sandbox_hides_parent_environ(sandbox_on, tmp_path, monkeypatch):
    monkeypatch.setenv("GANTRY_SANDBOX_PARENT_MARKER", "parent-secret")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    parent = os.getpid()
    (workspace / "proc.py").write_text(
        "from pathlib import Path\n"
        f"p = Path('/proc/{parent}/environ')\n"
        "try:\n"
        "    data = p.read_bytes()\n"
        "    print(data.decode('utf-8', 'replace'))\n"
        "except OSError as exc:\n"
        "    print('hidden', type(exc).__name__)\n",
        encoding="utf-8",
    )
    output = run_sandboxed(
        [sys.executable, "proc.py"],
        workspace,
        timeout=8,
        output_cap=4000,
    )
    assert "parent-secret" not in output
    assert "hidden" in output


def test_sandbox_hides_sibling_workspace(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    sibling = tmp_path / "other"
    workspace.mkdir()
    sibling.mkdir()
    secret = sibling / "secret.txt"
    secret.write_text("sibling-secret\n", encoding="utf-8")
    (workspace / "sib.py").write_text(
        "from pathlib import Path\n"
        f"p = Path({str(secret)!r})\n"
        "try:\n"
        "    print(p.read_text())\n"
        "except OSError as exc:\n"
        "    print('hidden', type(exc).__name__)\n",
        encoding="utf-8",
    )
    output = run_sandboxed(
        [sys.executable, "sib.py"],
        workspace,
        timeout=8,
        output_cap=2000,
    )
    assert "sibling-secret" not in output
    assert "hidden" in output


def test_sandbox_stops_fork_bomb(sandbox_on, tmp_path, monkeypatch):
    monkeypatch.setenv("GANTRY_LOCAL_AGENT_SANDBOX_PIDS", "8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "bomb.py").write_text(
        "import os, time\n"
        "for _ in range(40):\n"
        "    if os.fork() == 0:\n"
        "        time.sleep(5)\n"
        "        os._exit(0)\n"
        "time.sleep(5)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    output = run_sandboxed(
        [sys.executable, "bomb.py"],
        workspace,
        timeout=6,
        output_cap=2000,
    )
    assert time.monotonic() - started < 6
    assert "pid cap" in output or "exit " in output


def test_sandbox_caps_huge_output(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "huge.py").write_text(
        "print('x' * 200000)\n",
        encoding="utf-8",
    )
    output = run_sandboxed(
        [sys.executable, "huge.py"],
        workspace,
        timeout=8,
        output_cap=2000,
    )
    assert "[truncated]" in output
    assert len(output) < 4000


def test_sandbox_kills_on_timeout(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "slow.py").write_text(
        "import time\ntime.sleep(20)\nprint('done')\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    with pytest.raises(RunnerError, match="timed out"):
        run_sandboxed(
            [sys.executable, "slow.py"],
            workspace,
            timeout=1,
            output_cap=2000,
        )
    assert time.monotonic() - started < 5


def test_runtime_refuses_run_command_when_sandbox_off(tmp_path, monkeypatch):
    monkeypatch.delenv("GANTRY_LOCAL_AGENT_SANDBOX", raising=False)
    from backend.services.runner import sandbox as sandbox_mod

    sandbox_mod._VERIFY_CACHE = None
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runtime = LocalToolRuntime(workspace)
    result = runtime.execute("run_command", {"command": "python3 hello.py"})
    assert result.startswith("error:")


def test_command_allowlist_rejects_shell(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(RunnerError, match="allowlisted"):
        validate_command_argv(parse_command("curl https://example.com"), workspace)
    with pytest.raises(RunnerError, match="not allowlisted"):
        validate_command_argv(["python3", "-c", "print(1)"], workspace)


def test_read_regular_bytes_rejects_fifo_without_blocking(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    started = time.monotonic()
    with pytest.raises(RunnerError):
        read_regular_bytes(fifo, 100)
    assert time.monotonic() - started < 1


def test_diff_paths_requires_unified_headers():
    with pytest.raises(InvalidDiffError, match="---/\\+\\+\\+"):
        diff_paths("diff --git a/a.txt b/a.txt\n@@ -1 +1 @@\n-a\n+b\n")


def test_sensitive_diff_paths_flags_conftest_ci_and_hooks():
    flagged = sensitive_diff_paths(
        ["src/app.py", "conftest.py", ".github/workflows/ci.yml", "hooks/pre-commit"]
    )
    assert flagged == ["conftest.py", ".github/workflows/ci.yml", "hooks/pre-commit"]


def test_rejects_this_network_addresses():
    assert allowed_local_model_host("0.0.0.1") is False
    assert allowed_local_model_host("0.1.2.3") is False
    assert allowed_local_model_host("127.0.0.1") is True
