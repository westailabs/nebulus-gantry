"""Local coding-agent adapter: tool loop, sandbox, allowlist, and budgets."""
from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.local_model_url import (  # noqa: E402
    LocalModelUrlError,
    allowed_local_model_host,
    validate_local_model_url,
)
from backend.services.runner.adapters import get_adapter  # noqa: E402
from backend.services.runner.adapters.local import (  # noqa: E402
    LocalAdapter,
    LocalAgentError,
    ModelTurn,
    OllamaChatClient,
    validate_local_agent_url,
)
from backend.services.runner.diffs import diff_paths, make_delete_diff, make_file_diff  # noqa: E402
from backend.services.runner.errors import RunnerError  # noqa: E402
from backend.services.runner.local_tools import TOOL_NAMES, LocalToolRuntime  # noqa: E402
from backend.services.runner.local_workspace import (  # noqa: E402
    cleanup_workspace,
    prepare_workspace,
    resolve_workspace_path,
    snapshot_workspace,
)
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

_FAKE_GHP = "ghp_" + ("A" * 24)


def _settings(**overrides: Any) -> dict[str, Any]:
    data = {
        "url": "http://localhost:11434",
        "model": "qwen3.6:27b",
        "max_steps": 30,
        "timeout": 30,
        "max_tokens": 256,
        "max_output_tokens": 4096,
        "tool_output_cap": 2000,
        "max_tool_calls_per_turn": 8,
    }
    data.update(overrides)
    return data


class ScriptedClient:
    """Deterministic stand-in for the local Ollama chat client."""

    def __init__(self, turns: list[ModelTurn], delay: float = 0.0) -> None:
        self.turns = list(turns)
        self.delay = delay
        self.calls = 0
        self.timeouts: list[float] = []

    def complete(self, messages, tools, *, max_tokens, timeout) -> ModelTurn:
        del messages, tools, max_tokens
        self.calls += 1
        self.timeouts.append(timeout)
        if self.delay:
            time.sleep(self.delay)
        if not self.turns:
            return ModelTurn(content="no more turns")
        return self.turns.pop(0)


def _tool(name: str, arguments: dict[str, Any], call_id: str = "c1") -> ModelTurn:
    return ModelTurn(tool_calls=[{"id": call_id, "name": name, "arguments": arguments}])


@pytest.fixture
def worktree(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "backend.services.runner.worktree.settings.worktree_root",
        str(tmp_path / "worktrees"),
    )
    monkeypatch.setenv("GANTRY_LOCAL_AGENT_WORKSPACE_ROOT", str(tmp_path / "agent-ws"))
    path = get_or_create_worktree("task-local")
    return path


class TestLocalAdapterLoop:
    def test_registry_includes_local(self):
        assert isinstance(get_adapter("local"), LocalAdapter)

    def test_tools_are_read_write_and_finish_only(self):
        assert TOOL_NAMES == ("list_files", "read_file", "write_file", "finish")
        assert "run_command" not in TOOL_NAMES

    def test_tool_call_loop_writes_diff_and_leaves_worktree(self, worktree, tmp_path):
        client = ScriptedClient(
            [
                _tool("write_file", {"path": "index.html", "content": "<h1>Hi</h1>\n"}),
                _tool("finish", {"summary": "Add a heading"}, call_id="c2"),
            ]
        )
        plan = LocalAdapter(client=client, settings=_settings()).run_plan(
            "task-local", "make a page", str(worktree),
        )
        assert plan.adapter == "local"
        assert diff_paths(plan.diff) == ["index.html"]
        assert "+<h1>Hi</h1>" in plan.diff
        assert any("write_file" in step for step in plan.steps)
        assert any("finish" in step for step in plan.steps)
        assert plan.summary == "Add a heading"
        assert not (worktree / "index.html").exists()
        assert client.calls == 2
        leftover = list((tmp_path / "agent-ws").glob("*")) if (tmp_path / "agent-ws").exists() else []
        assert leftover == []

    def test_step_limit_stops_the_loop(self, worktree):
        turns = [_tool("list_files", {"path": "."}, call_id=f"c{i}") for i in range(5)]
        client = ScriptedClient(turns)
        with pytest.raises(LocalAgentError, match="step limit"):
            LocalAdapter(client=client, settings=_settings(max_steps=3)).run_plan(
                "task-local", "loop", str(worktree),
            )
        assert client.calls == 3

    def test_wall_clock_timeout(self, worktree):
        client = ScriptedClient(
            [_tool("list_files", {"path": "."})],
            delay=0.2,
        )
        with pytest.raises(LocalAgentError, match="wall-clock"):
            LocalAdapter(client=client, settings=_settings(timeout=0.05)).run_plan(
                "task-local", "slow", str(worktree),
            )

    def test_deadline_is_checked_between_tool_calls(self, worktree, monkeypatch):
        original = LocalToolRuntime.execute

        def slow_execute(self, name, arguments):
            time.sleep(0.12)
            return original(self, name, arguments)

        monkeypatch.setattr(LocalToolRuntime, "execute", slow_execute)
        client = ScriptedClient(
            [
                ModelTurn(
                    tool_calls=[
                        {"id": "c1", "name": "list_files", "arguments": {"path": "."}},
                        {"id": "c2", "name": "list_files", "arguments": {"path": "."}},
                    ]
                )
            ]
        )
        with pytest.raises(LocalAgentError, match="wall-clock"):
            LocalAdapter(client=client, settings=_settings(timeout=0.1)).run_plan(
                "task-local", "slow tools", str(worktree),
            )

    def test_model_timeout_is_clamped_to_remaining_budget(self, worktree):
        client = ScriptedClient(
            [
                _tool("write_file", {"path": "a.txt", "content": "x\n"}),
                _tool("finish", {"summary": "done"}, call_id="c2"),
            ]
        )
        LocalAdapter(client=client, settings=_settings(timeout=5)).run_plan(
            "task-local", "clamp", str(worktree),
        )
        assert client.timeouts
        assert all(0 < value <= 5 for value in client.timeouts)
        assert client.timeouts[1] <= client.timeouts[0]

    def test_caps_tool_calls_per_turn(self, worktree):
        client = ScriptedClient(
            [
                ModelTurn(
                    tool_calls=[
                        {"id": f"c{i}", "name": "list_files", "arguments": {"path": "."}}
                        for i in range(4)
                    ]
                )
            ]
        )
        with pytest.raises(LocalAgentError, match="per-turn tool call cap"):
            LocalAdapter(
                client=client, settings=_settings(max_tool_calls_per_turn=2),
            ).run_plan("task-local", "many", str(worktree))

    def test_output_token_cap(self, worktree):
        client = ScriptedClient(
            [ModelTurn(tool_calls=[{"id": "c1", "name": "list_files", "arguments": {}}], output_tokens=50)]
        )
        with pytest.raises(LocalAgentError, match="token cap"):
            LocalAdapter(
                client=client, settings=_settings(max_output_tokens=10),
            ).run_plan("task-local", "cap", str(worktree))

    def test_output_tokens_fallback_when_usage_missing(self, worktree):
        client = ScriptedClient(
            [
                ModelTurn(
                    content="x" * 80,
                    tool_calls=[{"id": "c1", "name": "list_files", "arguments": {}}],
                    output_tokens=0,
                )
            ]
        )
        with pytest.raises(LocalAgentError, match="token cap"):
            LocalAdapter(
                client=client, settings=_settings(max_output_tokens=5),
            ).run_plan("task-local", "fallback", str(worktree))

    def test_redacts_ghp_token_in_steps_and_summary(self, worktree):
        client = ScriptedClient(
            [
                _tool("write_file", {"path": "secret.txt", "content": f"token {_FAKE_GHP}\n"}),
                _tool("read_file", {"path": "secret.txt"}, call_id="c2"),
                _tool("finish", {"summary": f"stored {_FAKE_GHP}"}, call_id="c3"),
            ]
        )
        plan = LocalAdapter(client=client, settings=_settings()).run_plan(
            "task-local", "redact", str(worktree),
        )
        joined = "\n".join(plan.steps) + "\n" + plan.summary
        assert _FAKE_GHP not in joined
        assert "ghp_[REDACTED]" in joined
        assert _FAKE_GHP not in plan.summary
        assert "ghp_[REDACTED]" in plan.summary

    def test_parse_error_is_a_tool_error_not_a_crash(self, worktree):
        client = ScriptedClient(
            [
                ModelTurn(
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "read_file",
                            "arguments": {},
                            "parse_error": "error: tool arguments are not valid JSON",
                        }
                    ]
                ),
                _tool("write_file", {"path": "ok.txt", "content": "ok\n"}, call_id="c2"),
                _tool("finish", {"summary": "recovered"}, call_id="c3"),
            ]
        )
        plan = LocalAdapter(client=client, settings=_settings()).run_plan(
            "task-local", "parse", str(worktree),
        )
        assert any("not valid JSON" in step for step in plan.steps)
        assert diff_paths(plan.diff) == ["ok.txt"]


class TestWorkspaceSandbox:
    def test_rejects_absolute_and_parent_paths(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        with pytest.raises(RunnerError, match="Absolute"):
            resolve_workspace_path(workspace, "/etc/passwd")
        with pytest.raises(RunnerError, match="escapes"):
            resolve_workspace_path(workspace, "../secret.txt")
        with pytest.raises(RunnerError, match="escapes"):
            resolve_workspace_path(workspace, "ok/../../etc/passwd")

    def test_rejects_empty_and_dot_file_paths(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        runtime = LocalToolRuntime(workspace)
        for path in ("", ".", "./"):
            assert runtime.execute("read_file", {"path": path}).startswith("error:")
            assert runtime.execute("write_file", {"path": path, "content": "x"}).startswith("error:")
        listed = runtime.execute("list_files", {"path": "."})
        assert not listed.startswith("error:")

    def test_rejects_git_paths_and_dead_symlinks(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / ".git").mkdir()
        (workspace / ".git" / "config").write_text("x\n", encoding="utf-8")
        (workspace / "dead").symlink_to(workspace / "missing.txt")
        with pytest.raises(RunnerError, match="Git metadata"):
            resolve_workspace_path(workspace, ".git/config")
        with pytest.raises(RunnerError, match="Dead symlink"):
            resolve_workspace_path(workspace, "dead", must_exist=True)
        runtime = LocalToolRuntime(workspace)
        assert runtime.execute("read_file", {"path": ".git/config"}).startswith("error:")
        assert runtime.execute("read_file", {"path": "dead"}).startswith("error:")

    def test_rejects_symlink_escape(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        (workspace / "link.txt").symlink_to(outside)
        with pytest.raises(RunnerError, match="[Ss]ymlink|escapes"):
            resolve_workspace_path(workspace, "link.txt", must_exist=True)
        runtime = LocalToolRuntime(workspace)
        result = runtime.execute("read_file", {"path": "link.txt"})
        assert result.startswith("error:")
        write = runtime.execute("write_file", {"path": "link.txt", "content": "nope"})
        assert write.startswith("error:")
        assert outside.read_text(encoding="utf-8") == "secret\n"

    def test_rejects_hard_link_escape(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        linked = workspace / "hard.txt"
        os.link(outside, linked)
        assert linked.stat().st_nlink > 1
        with pytest.raises(RunnerError, match="Hard link"):
            resolve_workspace_path(workspace, "hard.txt", must_exist=True)
        runtime = LocalToolRuntime(workspace)
        assert runtime.execute("read_file", {"path": "hard.txt"}).startswith("error:")
        assert outside.read_text(encoding="utf-8") == "secret\n"

    def test_non_utf8_and_fifo_are_tool_errors(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "bin.dat").write_bytes(b"\xff\xfe\x00")
        fifo = workspace / "pipe"
        os.mkfifo(fifo)
        runtime = LocalToolRuntime(workspace)
        binary = runtime.execute("read_file", {"path": "bin.dat"})
        assert binary.startswith("error:")
        piped = runtime.execute("read_file", {"path": "pipe"})
        assert piped.startswith("error:")
        snap = snapshot_workspace(workspace)
        assert snap.get("bin.dat") == "[unreadable: not utf-8]"
        assert "pipe" not in snap
        assert stat.S_ISFIFO(fifo.stat().st_mode)

    def test_tools_cannot_write_outside_workspace(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        runtime = LocalToolRuntime(workspace)
        for path in ("../escape.txt", "/tmp/escape.txt", "foo/../../escape.txt"):
            result = runtime.execute("write_file", {"path": path, "content": "x"})
            assert result.startswith("error:")
        assert not (tmp_path / "escape.txt").exists()

    def test_prepare_workspace_is_unique_per_run(self, worktree):
        first = prepare_workspace("task-local", str(worktree))
        second = prepare_workspace("task-local", str(worktree))
        try:
            assert first != second
            assert first.is_dir() and second.is_dir()
            (first / "only-first.txt").write_text("a\n", encoding="utf-8")
            assert not (second / "only-first.txt").exists()
        finally:
            cleanup_workspace(first)
            cleanup_workspace(second)

    def test_prepare_workspace_does_not_copy_git_or_escaping_symlink(self, worktree, tmp_path):
        (worktree / "app.py").write_text("print(1)\n", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("nope\n", encoding="utf-8")
        (worktree / "leak.txt").symlink_to(outside)
        workspace = prepare_workspace("task-local", str(worktree))
        try:
            assert (workspace / "app.py").read_text(encoding="utf-8") == "print(1)\n"
            assert not (workspace / ".git").exists()
            assert not (workspace / "leak.txt").exists()
        finally:
            cleanup_workspace(workspace)

    def test_read_file_checks_size_before_reading(self, tmp_path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        target = workspace / "big.txt"
        target.write_text("x" * 100, encoding="utf-8")
        monkeypatch.setattr(
            "backend.services.runner.local_tools.MAX_FILE_BYTES", 10,
        )
        runtime = LocalToolRuntime(workspace)
        reads = {"count": 0}
        original = Path.read_bytes

        def wrapped(self):
            reads["count"] += 1
            return original(self)

        monkeypatch.setattr(Path, "read_bytes", wrapped)
        result = runtime.execute("read_file", {"path": "big.txt"})
        assert result.startswith("error:")
        assert reads["count"] == 0


class TestLocalAgentUrl:
    def test_rejects_public_host(self):
        with pytest.raises(LocalAgentError, match="loopback, ollama, or a private host"):
            validate_local_agent_url("http://example.com:11434")

    def test_allows_ollama_and_private_hosts(self):
        assert validate_local_agent_url("http://ollama:11434") == "http://ollama:11434"
        assert validate_local_agent_url("http://192.168.1.20:11434").startswith("http://192.168.")
        assert validate_local_agent_url("http://localhost:11434").startswith("http://localhost")
        assert validate_local_agent_url("http://[::1]:11434").startswith("http://[::1]")
        assert allowed_local_model_host("::ffff:127.0.0.1")

    @pytest.mark.parametrize(
        "url",
        [
            "http://0.0.0.0:11434",
            "http://0.1.2.3:11434",
            "http://[::]:11434",
            "http://169.254.169.254:11434",
            "http://[fe80::1]:11434",
            "http://224.0.0.1:11434",
            "http://[ff02::1]:11434",
            "http://240.0.0.1:11434",
            "http://[::ffff:0.0.0.0]:11434",
            "http://[::ffff:169.254.169.254]:11434",
            "http://[::ffff:8.8.8.8]:11434",
        ],
    )
    def test_rejects_unspecified_link_local_multicast_reserved_and_mapped(self, url):
        with pytest.raises(LocalAgentError, match="loopback, ollama, or a private host"):
            validate_local_agent_url(url)
        with pytest.raises(LocalModelUrlError, match="loopback, ollama, or a private host"):
            validate_local_model_url(url)

    def test_http_client_ignores_proxy_env(self):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "choices": [{"message": {"content": "", "tool_calls": []}, "finish_reason": "stop"}],
            "usage": {"completion_tokens": 1},
        }
        response.raise_for_status = MagicMock()
        with patch("backend.services.runner.adapters.local.httpx.Client") as client_cls:
            client = MagicMock()
            client.__enter__.return_value = client
            client.post.return_value = response
            client_cls.return_value = client
            OllamaChatClient("http://localhost:11434", "qwen3.6:27b").complete(
                [{"role": "user", "content": "hi"}],
                [],
                max_tokens=16,
                timeout=5,
            )
        assert client_cls.call_args.kwargs.get("trust_env") is False
        assert client.post.call_args.args[0].endswith("/v1/chat/completions")

    def test_missing_usage_uses_output_token_fallback(self):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "choices": [{"message": {"content": "hello world", "tool_calls": []}, "finish_reason": "stop"}],
        }
        response.raise_for_status = MagicMock()
        with patch("backend.services.runner.adapters.local.httpx.Client") as client_cls:
            client = MagicMock()
            client.__enter__.return_value = client
            client.post.return_value = response
            client_cls.return_value = client
            turn = OllamaChatClient("http://localhost:11434", "qwen3.6:27b").complete(
                [{"role": "user", "content": "hi"}],
                [],
                max_tokens=16,
                timeout=5,
            )
        assert turn.output_tokens > 0


class TestEmptyFileDiffs:
    def test_delete_of_empty_file_passes_git_apply_check(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
        (repo / "empty.txt").write_bytes(b"")
        subprocess.run(["git", "add", "empty.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
        diff = make_delete_diff("empty.txt", "")
        assert diff_paths(diff) == ["empty.txt"]
        patch = tmp_path / "empty.patch"
        patch.write_text(diff, encoding="utf-8")
        checked = subprocess.run(
            ["git", "apply", "--check", str(patch)],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        assert checked.returncode == 0, checked.stderr

    def test_create_of_empty_file_passes_git_apply_check(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
        (repo / "keep.txt").write_text("keep\n", encoding="utf-8")
        subprocess.run(["git", "add", "keep.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
        diff = make_file_diff("blank.txt", None, "")
        assert diff_paths(diff) == ["blank.txt"]
        patch = tmp_path / "blank.patch"
        patch.write_text(diff, encoding="utf-8")
        checked = subprocess.run(
            ["git", "apply", "--check", str(patch)],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        assert checked.returncode == 0, checked.stderr
