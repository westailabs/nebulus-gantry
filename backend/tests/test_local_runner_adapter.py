"""Local coding-agent adapter: tool loop, sandbox, allowlist, and budgets."""
from __future__ import annotations

import os
import time
from typing import Any
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.runner.adapters import get_adapter  # noqa: E402
from backend.services.runner.adapters.local import (  # noqa: E402
    LocalAdapter,
    LocalAgentError,
    ModelTurn,
    OllamaChatClient,
    validate_local_agent_url,
)
from backend.services.runner.diffs import diff_paths  # noqa: E402
from backend.services.runner.errors import RunnerError  # noqa: E402
from backend.services.runner.local_tools import (  # noqa: E402
    LocalToolRuntime,
    parse_command,
    validate_command_argv,
)
from backend.services.runner.local_workspace import (  # noqa: E402
    prepare_workspace,
    resolve_workspace_path,
)
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402


def _settings(**overrides: Any) -> dict[str, Any]:
    data = {
        "url": "http://localhost:11434",
        "model": "qwen3.6:27b",
        "max_steps": 30,
        "timeout": 30,
        "max_tokens": 256,
        "max_output_tokens": 4096,
        "command_timeout": 5,
        "tool_output_cap": 2000,
    }
    data.update(overrides)
    return data


class ScriptedClient:
    """Deterministic stand-in for the local Ollama chat client."""

    def __init__(self, turns: list[ModelTurn], delay: float = 0.0) -> None:
        self.turns = list(turns)
        self.delay = delay
        self.calls = 0

    def complete(self, messages, tools, *, max_tokens, timeout) -> ModelTurn:
        del messages, tools, max_tokens, timeout
        self.calls += 1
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

    def test_tool_call_loop_writes_diff_and_leaves_worktree(self, worktree):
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

    def test_output_token_cap(self, worktree):
        client = ScriptedClient(
            [ModelTurn(tool_calls=[{"id": "c1", "name": "list_files", "arguments": {}}], output_tokens=50)]
        )
        with pytest.raises(LocalAgentError, match="token cap"):
            LocalAdapter(
                client=client, settings=_settings(max_output_tokens=10),
            ).run_plan("task-local", "cap", str(worktree))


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

    def test_tools_cannot_write_outside_workspace(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        runtime = LocalToolRuntime(workspace)
        for path in ("../escape.txt", "/tmp/escape.txt", "foo/../../escape.txt"):
            result = runtime.execute("write_file", {"path": path, "content": "x"})
            assert result.startswith("error:")
        assert not (tmp_path / "escape.txt").exists()

    def test_prepare_workspace_does_not_copy_git_or_escaping_symlink(self, worktree, tmp_path):
        (worktree / "app.py").write_text("print(1)\n", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("nope\n", encoding="utf-8")
        (worktree / "leak.txt").symlink_to(outside)
        workspace = prepare_workspace("task-local", str(worktree))
        assert (workspace / "app.py").read_text(encoding="utf-8") == "print(1)\n"
        assert not (workspace / ".git").exists()
        assert not (workspace / "leak.txt").exists()


class TestCommandAllowlist:
    def test_rejects_network_and_shell_commands(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        for command in ("curl https://example.com", "bash -lc id", "git push", "pip install x"):
            argv = parse_command(command)
            with pytest.raises(RunnerError, match="allowlisted"):
                validate_command_argv(argv, workspace)

    def test_rejects_python_dash_c(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        with pytest.raises(RunnerError, match="not allowlisted"):
            validate_command_argv(["python3", "-c", "print(1)"], workspace)

    def test_allows_python_script_and_pytest(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "hello.py").write_text("print('ok')\n", encoding="utf-8")
        argv = validate_command_argv(["python3", "hello.py"], workspace)
        assert argv[-1] == "hello.py"
        pytest_argv = validate_command_argv(["python3", "-m", "pytest", "-q"], workspace)
        assert pytest_argv[-3:] == ["pytest", "-q"] or "pytest" in pytest_argv

    def test_run_command_executes_python_in_workspace(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "hello.py").write_text("print('workspace-ok')\n", encoding="utf-8")
        runtime = LocalToolRuntime(workspace, command_timeout=5)
        result = runtime.execute("run_command", {"command": "python3 hello.py"})
        assert "workspace-ok" in result
        denied = runtime.execute("run_command", {"command": "curl http://127.0.0.1"})
        assert denied.startswith("error:")


class TestLocalAgentUrl:
    def test_rejects_public_host(self):
        with pytest.raises(LocalAgentError, match="loopback, ollama, or a private host"):
            validate_local_agent_url("http://example.com:11434")

    def test_allows_ollama_and_private_hosts(self):
        assert validate_local_agent_url("http://ollama:11434") == "http://ollama:11434"
        assert validate_local_agent_url("http://192.168.1.20:11434").startswith("http://192.168.")
        assert validate_local_agent_url("http://localhost:11434").startswith("http://localhost")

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
