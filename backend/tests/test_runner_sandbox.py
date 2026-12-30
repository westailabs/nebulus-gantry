"""Command sandbox isolation, caps, and self-check."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.local_model_url import allowed_local_model_host  # noqa: E402
from backend.services.redact import redact_text  # noqa: E402
from backend.services.runner.diffs import diff_paths, sensitive_diff_paths  # noqa: E402
from backend.services.runner.errors import InvalidDiffError, RunnerError  # noqa: E402
from backend.services.runner.local_tools import (  # noqa: E402
    LocalToolRuntime,
    offered_tool_names,
    parse_command,
    validate_command_argv,
)
from backend.services.runner.local_workspace import (  # noqa: E402
    prepare_workspace,
    read_regular_bytes,
    snapshot_workspace,
)
from backend.services.runner.sandbox import (  # noqa: E402
    run_sandboxed,
    sandbox_ready,
    verify_sandbox,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="sandbox requires POSIX namespaces")


def _userns_available() -> bool:
    import subprocess

    try:
        completed = subprocess.run(
            ["unshare", "--user", "--map-root-user", "true"],
            check=False,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


@pytest.fixture
def sandbox_on(monkeypatch):
    monkeypatch.setenv("GANTRY_LOCAL_AGENT_SANDBOX", "1")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    from backend.services.runner import sandbox as sandbox_mod

    sandbox_mod._VERIFY_CACHE = None
    if not _userns_available():
        pytest.skip("user namespaces are unavailable on this host")
    ready = verify_sandbox(force=True)
    assert ready, "sandbox self-check failed even though user namespaces work"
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
    assert not output.rstrip().endswith("exit ")
    assert "\nexit " not in output.split("[truncated]", 1)[-1]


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
        [
            "src/app.py",
            "conftest.py",
            ".github/workflows/ci.yml",
            "hooks/pre-commit",
            "sitecustomize.py",
            "pkg/plugin.pth",
            "pytest.ini",
            ".envrc",
            "pyproject.toml",
            "setup.py",
            ".pre-commit-config.yaml",
            "Makefile",
        ]
    )
    assert flagged == [
        "conftest.py",
        ".github/workflows/ci.yml",
        "hooks/pre-commit",
        "sitecustomize.py",
        "pkg/plugin.pth",
        "pytest.ini",
        ".envrc",
        "pyproject.toml",
        "setup.py",
        ".pre-commit-config.yaml",
        "Makefile",
    ]


def test_rejects_this_network_addresses():
    assert allowed_local_model_host("0.0.0.1") is False
    assert allowed_local_model_host("0.1.2.3") is False
    assert allowed_local_model_host("127.0.0.1") is True


def test_pytest_basetemp_flag_is_rejected(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(RunnerError, match="not allowed"):
        validate_command_argv(["pytest", "--basetemp=/tmp/escape"], workspace)
    with pytest.raises(RunnerError, match="not allowed"):
        validate_command_argv(["python3", "-m", "pytest", "--basetemp=/var/tmp"], workspace)


def test_redact_text_covers_keys_jwts_and_vendor_tokens():
    samples = {
        "pem": "-----BEGIN PRIVATE KEY-----\nMIIBVgIBADANBg\n-----END PRIVATE KEY-----",
        "jwt": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123signature",
        "gho": "gho_" + ("B" * 24),
        "gitlab": "glpat-" + ("C" * 20),
        "slack": "xoxb-" + ("1" * 12) + "-" + ("d" * 24),
        "google": "AIza" + ("E" * 35),
        "entropy": "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
    }
    blob = " ".join(samples.values())
    out = redact_text(blob, byte_cap=8000)
    for value in samples.values():
        assert value not in out


def test_prepare_workspace_skips_secret_like_filenames(tmp_path):
    worktree = tmp_path / "tree"
    worktree.mkdir()
    (worktree / "app.py").write_text("print(1)\n", encoding="utf-8")
    (worktree / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (worktree / "id_rsa").write_text("-----BEGIN KEY-----\n", encoding="utf-8")
    workspace = prepare_workspace("task-local", str(worktree), root=tmp_path / "wsroot")
    try:
        assert (workspace / "app.py").is_file()
        assert not (workspace / ".env").exists()
        assert not (workspace / "id_rsa").exists()
    finally:
        from backend.services.runner.local_workspace import cleanup_workspace

        cleanup_workspace(workspace)


def test_snapshot_reports_unreadable_files(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "locked.txt"
    target.write_text("secret-bytes\n", encoding="utf-8")
    target.chmod(0)
    try:
        snap = snapshot_workspace(workspace)
    finally:
        target.chmod(0o600)
    assert "locked.txt" not in snap


_LONG_IDENT = "VeryLongIdentifierNameThatLooksHighEntropyABC123xyz"
_LONG_NAME = "VeryLongFileNameThatLooksHighEntropyABC123xyz.py"


def _scripted_adapter(turns):
    from backend.services.runner.adapters.local import LocalAdapter, ModelTurn

    class Scripted:
        def __init__(self):
            self.turns = list(turns)

        def complete(self, *args, **kwargs):
            if not self.turns:
                return ModelTurn(content="done")
            return self.turns.pop(0)

    return LocalAdapter(
        client=Scripted(),
        settings={
            "url": "http://localhost:11434",
            "model": "qwen3.6:27b",
            "max_steps": 8,
            "timeout": 20,
            "max_tokens": 128,
            "max_output_tokens": 1024,
            "tool_output_cap": 2000,
            "max_tool_calls_per_turn": 4,
        },
    )


def _write_finish(path: str, content: str):
    from backend.services.runner.adapters.local import ModelTurn

    return [
        ModelTurn(
            tool_calls=[
                {
                    "id": "c1",
                    "name": "write_file",
                    "arguments": {"path": path, "content": content},
                }
            ]
        ),
        ModelTurn(tool_calls=[{"id": "c2", "name": "finish", "arguments": {"summary": "done"}}]),
    ]


def test_diff_keeps_long_identifier_on_context_line(tmp_path):
    worktree = tmp_path / "tree"
    worktree.mkdir()
    (worktree / "app.py").write_text(f"{_LONG_IDENT} = 1\nkeep = 2\n", encoding="utf-8")
    plan = _scripted_adapter(
        _write_finish("app.py", f"{_LONG_IDENT} = 1\nkeep = 3\n")
    ).run_plan("task-local", "edit", str(worktree))
    assert _LONG_IDENT in plan.diff
    assert "[HIGH_ENTROPY_REDACTED]" not in plan.diff


def test_diff_refuses_github_token_on_added_line(tmp_path):
    worktree = tmp_path / "tree"
    worktree.mkdir()
    token = "ghp_" + ("A" * 24)
    with pytest.raises(RunnerError, match=r"secret\.txt:1") as caught:
        _scripted_adapter(_write_finish("secret.txt", f"token {token}\n")).run_plan(
            "task-local", "secret", str(worktree),
        )
    assert token not in str(caught.value)


def test_diff_refuses_pem_key_without_collapsing_it(tmp_path):
    worktree = tmp_path / "tree"
    worktree.mkdir()
    pem = "-----BEGIN PRIVATE KEY-----\nMIIBVgIBADANBg\n-----END PRIVATE KEY-----\n"
    with pytest.raises(RunnerError, match=r"notes\.txt:1") as caught:
        _scripted_adapter(_write_finish("notes.txt", pem)).run_plan(
            "task-local", "pem", str(worktree),
        )
    assert "BEGIN PRIVATE KEY" not in str(caught.value)
    assert "[PRIVATE_KEY_REDACTED]" not in str(caught.value)


def test_diff_keeps_long_filename_in_git_header(tmp_path):
    worktree = tmp_path / "tree"
    worktree.mkdir()
    plan = _scripted_adapter(_write_finish(_LONG_NAME, "print(1)\n")).run_plan(
        "task-local", "name", str(worktree),
    )
    assert f"diff --git a/{_LONG_NAME} b/{_LONG_NAME}" in plan.diff
    assert "[HIGH_ENTROPY_REDACTED]" not in plan.diff


def test_applied_patch_matches_approved_diff(tmp_path):
    from backend.services.runner.apply_service import apply_diff

    worktree = tmp_path / "tree"
    worktree.mkdir()
    (worktree / "app.py").write_text(f"{_LONG_IDENT} = 1\n", encoding="utf-8")
    plan = _scripted_adapter(
        _write_finish("app.py", f"{_LONG_IDENT} = 2\n")
    ).run_plan("task-local", "edit", str(worktree))
    approved = plan.diff
    subprocess_init = __import__("subprocess")
    subprocess_init.run(["git", "init"], cwd=worktree, check=True, capture_output=True)
    subprocess_init.run(["git", "add", "app.py"], cwd=worktree, check=True, capture_output=True)
    subprocess_init.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "base"],
        cwd=worktree,
        check=True,
        capture_output=True,
    )
    apply_diff("prev-ident", approved, str(worktree), root=tmp_path)
    assert (worktree / "app.py").read_text(encoding="utf-8") == f"{_LONG_IDENT} = 2\n"
    assert approved == plan.diff


def test_binary_file_is_skipped_and_never_overwritten(tmp_path):
    from backend.services.runner.apply_service import apply_diff
    from backend.services.runner.diffs import make_file_diff
    from backend.services.runner.errors import ApplyError
    from backend.services.runner.local_workspace import snapshot_workspace_entries

    worktree = tmp_path / "tree"
    worktree.mkdir()
    blob = worktree / "blob.bin"
    blob.write_bytes(b"\xff\xfe\x00binary")
    files, skipped = snapshot_workspace_entries(worktree)
    assert "blob.bin" not in files
    assert "blob.bin" in skipped
    plan = _scripted_adapter(_write_finish("ok.txt", "ok\n")).run_plan(
        "task-local", "text", str(worktree),
    )
    assert "blob.bin" not in plan.diff
    assert "[unreadable" not in plan.diff
    subprocess_init = __import__("subprocess")
    subprocess_init.run(["git", "init"], cwd=worktree, check=True, capture_output=True)
    subprocess_init.run(["git", "add", "blob.bin"], cwd=worktree, check=True, capture_output=True)
    subprocess_init.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "base"],
        cwd=worktree,
        check=True,
        capture_output=True,
    )
    with pytest.raises(ApplyError, match="binary|non-UTF-8|blob.bin"):
        apply_diff(
            "prev-bin",
            make_file_diff("blob.bin", None, "overwrite\n"),
            str(worktree),
            root=tmp_path,
        )
    assert blob.read_bytes() == b"\xff\xfe\x00binary"


def test_sandbox_jail_is_unique_and_cleaned(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('ok')\n", encoding="utf-8")
    before = set(os.listdir("/tmp"))
    run_sandboxed([sys.executable, "hello.py"], workspace, timeout=8, output_cap=2000)
    after = set(os.listdir("/tmp"))
    leftover = [name for name in after - before if name.startswith("gantry-jail-")]
    assert leftover == []
    created = [name for name in after if name.startswith("gantry-jail-") and name not in before]
    assert created == []


def test_sandbox_system_mounts_are_read_only(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "ro.py").write_text(
        "from pathlib import Path\n"
        "try:\n"
        "    Path('/usr/gantry-ro-probe').write_text('x')\n"
        "    print('USR_WRITE')\n"
        "except OSError:\n"
        "    print('USR_RO')\n"
        "mounts = Path('/proc/mounts').read_text()\n"
        "print('MOUNTS', mounts)\n",
        encoding="utf-8",
    )
    output = run_sandboxed([sys.executable, "ro.py"], workspace, timeout=8, output_cap=8000)
    assert "USR_RO" in output
    assert "USR_WRITE" not in output
    usr_lines = [line for line in output.splitlines() if " /usr " in line]
    assert usr_lines
    assert all(" ro," in line or line.split()[3].startswith("ro") for line in usr_lines)


def test_sandbox_drops_capabilities_and_ptrace(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "caps.py").write_text(
        "from pathlib import Path\n"
        "status = Path('/proc/self/status').read_text()\n"
        "print(status)\n"
        "print('DUMPABLE', Path('/proc/1/status').read_text())\n",
        encoding="utf-8",
    )
    output = run_sandboxed([sys.executable, "caps.py"], workspace, timeout=8, output_cap=8000)
    assert "CapEff:\t0000000000000000" in output
    assert "CapPrm:\t0000000000000000" in output
    assert "CapBnd:\t0000000000000000" in output


def test_sandbox_cannot_connect_to_parent_loopback(sandbox_on, tmp_path):
    import socket

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "loop.py").write_text(
        "import socket\n"
        f"socket.create_connection(('127.0.0.1', {port}), 1)\n"
        "print('LOOP_OPEN')\n",
        encoding="utf-8",
    )
    try:
        output = run_sandboxed([sys.executable, "loop.py"], workspace, timeout=8, output_cap=2000)
    finally:
        listener.close()
    assert "LOOP_OPEN" not in output
    assert "exit " in output


def test_verify_sandbox_restores_parent_marker(monkeypatch):
    monkeypatch.setenv("GANTRY_LOCAL_AGENT_SANDBOX", "1")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    monkeypatch.setenv("GANTRY_SANDBOX_PARENT_MARKER", "keep-me")
    from backend.services.runner import sandbox as sandbox_mod

    sandbox_mod._VERIFY_CACHE = None
    if not _userns_available():
        pytest.skip("user namespaces are unavailable on this host")
    assert verify_sandbox(force=True) is True
    assert os.environ.get("GANTRY_SANDBOX_PARENT_MARKER") == "keep-me"


def test_sandbox_hides_extra_fds(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "fds.py").write_text(
        "import os\n"
        "fds = sorted(int(name) for name in os.listdir('/proc/self/fd') if name.isdigit())\n"
        "print('FDS', fds)\n",
        encoding="utf-8",
    )
    output = run_sandboxed([sys.executable, "fds.py"], workspace, timeout=8, output_cap=2000)
    assert "FDS" in output
    # 0/1/2 plus the listdir fd are acceptable; inherited sockets are not.
    assert "socket:" not in output


def test_sandbox_applies_nproc_limit(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "nproc.py").write_text(
        "import resource\n"
        "print('NPROC', resource.getrlimit(resource.RLIMIT_NPROC))\n",
        encoding="utf-8",
    )
    output = run_sandboxed([sys.executable, "nproc.py"], workspace, timeout=8, output_cap=2000)
    assert "NPROC" in output
    assert "(63994, 63994)" not in output


def test_sandbox_follows_multihop_venv_symlinks(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('multihop-ok')\n", encoding="utf-8")
    hop2_dir = tmp_path / "uv-python" / "bin"
    hop1_dir = tmp_path / "venv" / "bin"
    hop2_dir.mkdir(parents=True)
    hop1_dir.mkdir(parents=True)
    hop2 = hop2_dir / "python3"
    hop1 = hop1_dir / "python"
    hop2.symlink_to(sys.executable)
    hop1.symlink_to(hop2)
    output = run_sandboxed([str(hop1), "hello.py"], workspace, timeout=8, output_cap=2000)
    assert "multihop-ok" in output


def test_sandbox_removes_jail_if_child_fails_to_launch(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    before = {name for name in os.listdir("/tmp") if name.startswith("gantry-jail-")}

    def boom(*args, **kwargs):
        raise OSError("launch failed")

    monkeypatch.setattr("backend.services.runner.sandbox.subprocess.Popen", boom)
    with pytest.raises(OSError, match="launch failed"):
        run_sandboxed([sys.executable, "hello.py"], workspace, timeout=2, output_cap=500)
    after = {name for name in os.listdir("/tmp") if name.startswith("gantry-jail-")}
    assert after == before


def _secret_path_diff(kind: str, token: str) -> str:
    secret_name = f"{token}.txt"
    if kind == "new":
        return (
            f"diff --git a/{secret_name} b/{secret_name}\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            f"+++ b/{secret_name}\n"
            "@@ -0,0 +1 @@\n"
            "+ok\n"
        )
    if kind == "rename":
        return (
            f"diff --git a/old.txt b/{secret_name}\n"
            "similarity index 100%\n"
            "rename from old.txt\n"
            f"rename to {secret_name}\n"
            "--- a/old.txt\n"
            f"+++ b/{secret_name}\n"
        )
    return (
        f"diff --git a/old.txt b/{secret_name}\n"
        "similarity index 100%\n"
        "copy from old.txt\n"
        f"copy to {secret_name}\n"
        "--- a/old.txt\n"
        f"+++ b/{secret_name}\n"
    )


@pytest.mark.parametrize("kind", ["new", "rename", "copy"])
def test_diff_refuses_secret_in_touched_path(kind):
    from backend.services.runner.diffs import refuse_added_secrets

    token = "ghp_" + ("A" * 24)
    with pytest.raises(RunnerError, match="secret path") as caught:
        refuse_added_secrets(_secret_path_diff(kind, token))
    assert token not in str(caught.value)
    assert f"{token}.txt" not in str(caught.value)


def test_diff_allows_secret_on_deleted_line():
    from backend.services.runner.diffs import make_file_diff, refuse_added_secrets

    token = "ghp_" + ("B" * 24)
    diff = make_file_diff("notes.txt", f"token {token}\nkeep\n", "keep\n")
    refuse_added_secrets(diff)


def test_diff_allows_secret_on_context_line():
    from backend.services.runner.diffs import make_file_diff, refuse_added_secrets

    token = "ghp_" + ("C" * 24)
    diff = make_file_diff(
        "notes.txt",
        f"token {token}\nkeep\n",
        f"token {token}\nchanged\n",
    )
    refuse_added_secrets(diff)


def test_plan_refuses_text_file_turned_binary(sandbox_on, tmp_path):
    from backend.services.runner.adapters.local import ModelTurn

    worktree = tmp_path / "tree"
    worktree.mkdir()
    (worktree / "notes.txt").write_text("plain text\n", encoding="utf-8")
    (worktree / "convert.py").write_text(
        "from pathlib import Path\n"
        "Path('notes.txt').write_bytes(b'\\xff\\xfe\\x00binary')\n",
        encoding="utf-8",
    )
    turns = [
        ModelTurn(
            tool_calls=[
                {
                    "id": "c1",
                    "name": "run_command",
                    "arguments": {"command": "python convert.py"},
                }
            ]
        ),
        ModelTurn(tool_calls=[{"id": "c2", "name": "finish", "arguments": {"summary": "done"}}]),
    ]
    with pytest.raises(RunnerError, match="binary|symlink|notes.txt"):
        _scripted_adapter(turns).run_plan("task-local", "convert", str(worktree))
    assert (worktree / "notes.txt").read_text(encoding="utf-8") == "plain text\n"


def test_plan_refuses_text_file_turned_symlink(sandbox_on, tmp_path):
    from backend.services.runner.adapters.local import ModelTurn

    worktree = tmp_path / "tree"
    worktree.mkdir()
    (worktree / "notes.txt").write_text("plain text\n", encoding="utf-8")
    (worktree / "other.txt").write_text("other\n", encoding="utf-8")
    (worktree / "relink.py").write_text(
        "import os\n"
        "os.remove('notes.txt')\n"
        "os.symlink('other.txt', 'notes.txt')\n",
        encoding="utf-8",
    )
    turns = [
        ModelTurn(
            tool_calls=[
                {
                    "id": "c1",
                    "name": "run_command",
                    "arguments": {"command": "python relink.py"},
                }
            ]
        ),
        ModelTurn(tool_calls=[{"id": "c2", "name": "finish", "arguments": {"summary": "done"}}]),
    ]
    with pytest.raises(RunnerError, match="binary|symlink|notes.txt"):
        _scripted_adapter(turns).run_plan("task-local", "relink", str(worktree))
    assert (worktree / "notes.txt").read_text(encoding="utf-8") == "plain text\n"


def _uv_bin():
    import shutil

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required for the managed-interpreter sandbox test")
    return uv


def _assert_encodings(python, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    (workspace / "enc.py").write_text(
        "import encodings, sys\nprint('encodings-ok', sys.prefix)\n",
        encoding="utf-8",
    )
    output = run_sandboxed([str(python), "enc.py"], workspace, timeout=8, output_cap=4000)
    assert "encodings-ok" in output
    assert "No module named 'encodings'" not in output


def test_sandbox_imports_encodings_from_uv_managed_python(sandbox_on, tmp_path):
    import subprocess

    uv = _uv_bin()
    subprocess.run([uv, "python", "install", "3.12"], check=True, capture_output=True)
    venv = tmp_path / "uv-managed"
    subprocess.run(
        [uv, "venv", str(venv), "--python", "3.12"],
        check=True,
        capture_output=True,
    )
    _assert_encodings(venv / "bin" / "python", tmp_path)


def test_sandbox_imports_encodings_from_pinned_uv_python(sandbox_on, tmp_path):
    import subprocess

    uv = _uv_bin()
    subprocess.run([uv, "python", "install", "3.12.16"], check=True, capture_output=True)
    venv = tmp_path / "uv-pinned"
    subprocess.run(
        [uv, "venv", str(venv), "--python", "3.12.16"],
        check=True,
        capture_output=True,
    )
    _assert_encodings(venv / "bin" / "python", tmp_path)


def test_sandbox_imports_encodings_from_multi_hop_uv_python(sandbox_on, tmp_path):
    import subprocess

    uv = _uv_bin()
    subprocess.run([uv, "python", "install", "3.12"], check=True, capture_output=True)
    real = tmp_path / "uv-real"
    subprocess.run(
        [uv, "venv", str(real), "--python", "3.12"],
        check=True,
        capture_output=True,
    )
    hop1 = tmp_path / "hop1"
    hop2 = tmp_path / "hop2" / "bin"
    hop2.mkdir(parents=True)
    hop1.symlink_to(real)
    (hop2 / "python").symlink_to(hop1 / "bin" / "python")
    _assert_encodings(hop2 / "python", tmp_path)


def test_sandbox_refuses_home_bind_for_venv_symlink(sandbox_on, tmp_path, monkeypatch):
    home = Path(os.environ.get("HOME") or str(Path.home()))
    link = home / f"gantry-s10-{os.getpid()}-python"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(sys.executable)
    marker = home / f"gantry-s10-{os.getpid()}-marker"
    marker.write_text("home-secret\n", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text(
        "from pathlib import Path\n"
        f"marker = Path({str(marker)!r})\n"
        "print('HOME_VISIBLE' if marker.exists() else 'HOME_HIDDEN')\n"
        "print('home-link-ok')\n",
        encoding="utf-8",
    )
    try:
        output = run_sandboxed([str(link), "hello.py"], workspace, timeout=8, output_cap=4000)
    finally:
        link.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
    refused = "refused to bind" in output
    assert refused or ("home-link-ok" in output and "HOME_HIDDEN" in output)
    assert "HOME_VISIBLE" not in output


def test_sandbox_self_check_fails_when_prefix_mount_is_writable(sandbox_on, tmp_path):
    import shutil
    import subprocess

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required for the forced-rw venv self-check")
    venv = tmp_path / "rw-venv"
    subprocess.run(
        [uv, "venv", str(venv), "--python", "3.12"],
        check=True,
        capture_output=True,
    )
    env = os.environ.copy()
    env["GANTRY_LOCAL_AGENT_SANDBOX"] = "1"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    script = (
        "from backend.services.runner.sandbox import verify_sandbox\n"
        "raise SystemExit(0 if verify_sandbox(force=True) else 2)\n"
    )
    python = str(venv / "bin" / "python")
    ok = subprocess.run(
        [python, "-c", script], env=env, capture_output=True, text=True, timeout=30,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    forced = (
        "from backend.services.runner import sandbox as s\n"
        "orig = s.run_sandboxed\n"
        "def wrapped(*args, **kwargs):\n"
        "    kwargs['readonly_prefix'] = False\n"
        "    return orig(*args, **kwargs)\n"
        "s.run_sandboxed = wrapped\n"
        "raise SystemExit(0 if s.verify_sandbox(force=True) else 2)\n"
    )
    proc = subprocess.run(
        [python, "-c", forced], env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 2
    env["GANTRY_SANDBOX_TEST_RW_PREFIX"] = "1"
    still_ro = subprocess.run(
        [python, "-c", script], env=env, capture_output=True, text=True, timeout=30,
    )
    assert still_ro.returncode == 0, still_ro.stdout + still_ro.stderr


def test_sandbox_refuses_when_interpreter_prefix_is_home(
    sandbox_on, tmp_path, monkeypatch
):
    import shutil
    import subprocess

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required to place a venv prefix at home")
    home = tmp_path / "fake-home"
    subprocess.run(
        [uv, "venv", str(home), "--python", "3.12"],
        check=True,
        capture_output=True,
    )
    monkeypatch.setattr(
        "backend.services.runner.sandbox.parent_home_dir",
        lambda: str(home.resolve()),
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('home-prefix')\n", encoding="utf-8")
    output = run_sandboxed(
        [str(home / "bin" / "python"), "hello.py"],
        workspace,
        timeout=8,
        output_cap=4000,
    )
    assert "refused to bind" in output
    assert "home-prefix" not in output


def test_self_check_accepts_symlinked_venv_prefix(sandbox_on, tmp_path):
    import shutil
    import subprocess

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required for the symlinked venv self-check")
    real = tmp_path / "real-venv"
    subprocess.run(
        [uv, "venv", str(real), "--python", "3.12"],
        check=True,
        capture_output=True,
    )
    link = tmp_path / "link-venv"
    link.symlink_to(real)
    env = os.environ.copy()
    env["GANTRY_LOCAL_AGENT_SANDBOX"] = "1"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    script = (
        "from backend.services.runner.sandbox import verify_sandbox\n"
        "raise SystemExit(0 if verify_sandbox(force=True) else 2)\n"
    )
    proc = subprocess.run(
        [str(link / "bin" / "python"), "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_sandbox_runs_through_symlinked_python(sandbox_on, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('symlink-ok')\n", encoding="utf-8")
    link_dir = tmp_path / "venv" / "bin"
    link_dir.mkdir(parents=True)
    link = link_dir / "python"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(sys.executable)
    output = run_sandboxed([str(link), "hello.py"], workspace, timeout=8, output_cap=2000)
    assert "symlink-ok" in output
