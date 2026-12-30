"""Local coding-agent adapter: tool loop against a private Ollama model.

The adapter never writes the git worktree. It copies the worktree into a
per-task workspace, lets the model call sandboxed tools, then returns a
unified diff plus a step log for the existing preview flow.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from backend.services.runner.adapters.base import PlanResult
from backend.services.runner.diffs import make_delete_diff, make_file_diff
from backend.services.runner.errors import RunnerError
from backend.services.runner.local_tools import TOOL_SCHEMAS, LocalToolRuntime
from backend.services.runner.local_workspace import prepare_workspace, snapshot_workspace
from backend.services.runner.worktree import validate_task_id

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_AGENT_URL = "http://localhost:11434"
DEFAULT_LOCAL_AGENT_MODEL = "qwen3.6:27b"
DEFAULT_MAX_STEPS = 30
DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_MAX_TOKENS = 2048
DEFAULT_MAX_OUTPUT_TOKENS = 16384
DEFAULT_COMMAND_TIMEOUT = 30
DEFAULT_TOOL_OUTPUT_CAP = 8000

SYSTEM_PROMPT = (
    "You are Gantry's local coding agent. You edit a private workspace for one "
    "task. Scope is static HTML/CSS/JS sites and Python projects. Use only the "
    "provided tools: list_files, read_file, write_file, run_command, finish. "
    "Stay inside the workspace. Do not request network access, git remotes, or "
    "package installs. When the change is ready, call finish with a short summary."
)


class LocalAgentError(RunnerError):
    """Local coding-agent configuration or runtime failure."""


@dataclass
class ModelTurn:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    output_tokens: int = 0
    finish_reason: str | None = None


class LocalModelClient(Protocol):
    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
        timeout: float,
    ) -> ModelTurn:
        ...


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


def _allowed_local_agent_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    if host in {"localhost", "ollama"}:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(address.is_loopback or address.is_private)


def validate_local_agent_url(url: str) -> str:
    """Allow only loopback, ollama, or private model hosts."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise LocalAgentError("Local agent URL must use HTTP on a local or private host.")
    if parsed.username or parsed.password:
        raise LocalAgentError("Local agent URL must not include credentials.")
    if not _allowed_local_agent_host(parsed.hostname or ""):
        raise LocalAgentError(
            "Local agent URL must point at loopback, ollama, or a private host."
        )
    return url


def local_agent_settings() -> dict[str, Any]:
    url = (os.getenv("GANTRY_LOCAL_AGENT_URL") or DEFAULT_LOCAL_AGENT_URL).strip().rstrip("/")
    url = url.removesuffix("/v1")
    model = (os.getenv("GANTRY_LOCAL_AGENT_MODEL") or DEFAULT_LOCAL_AGENT_MODEL).strip()
    return {
        "url": url or DEFAULT_LOCAL_AGENT_URL,
        "model": model or DEFAULT_LOCAL_AGENT_MODEL,
        "max_steps": _int_env("GANTRY_LOCAL_AGENT_MAX_STEPS", DEFAULT_MAX_STEPS),
        "timeout": _int_env("GANTRY_LOCAL_AGENT_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS),
        "max_tokens": _int_env("GANTRY_LOCAL_AGENT_MAX_TOKENS", DEFAULT_MAX_TOKENS),
        "max_output_tokens": _int_env(
            "GANTRY_LOCAL_AGENT_MAX_OUTPUT_TOKENS", DEFAULT_MAX_OUTPUT_TOKENS,
        ),
        "command_timeout": _int_env(
            "GANTRY_LOCAL_AGENT_COMMAND_TIMEOUT", DEFAULT_COMMAND_TIMEOUT,
        ),
        "tool_output_cap": _int_env(
            "GANTRY_LOCAL_AGENT_TOOL_OUTPUT_CAP", DEFAULT_TOOL_OUTPUT_CAP, minimum=256,
        ),
    }


def workspace_diff(before: dict[str, str], after: dict[str, str]) -> str:
    parts: list[str] = []
    for path in sorted(set(before) | set(after)):
        if path not in after:
            parts.append(make_delete_diff(path, before[path]))
        elif path not in before:
            parts.append(make_file_diff(path, None, after[path]))
        elif before[path] != after[path]:
            parts.append(make_file_diff(path, before[path], after[path]))
    return "".join(parts)


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _tool_calls_from_message(message: dict[str, Any]) -> list[dict[str, Any]]:
    raw = message.get("tool_calls") or []
    if not isinstance(raw, list):
        return []
    calls: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else item
        name = str(function.get("name") or "")
        if not name:
            continue
        calls.append(
            {
                "id": str(item.get("id") or f"call_{index + 1}"),
                "name": name,
                "arguments": _parse_arguments(function.get("arguments")),
            }
        )
    return calls


class OllamaChatClient:
    """OpenAI-compatible chat client for the local coding model."""

    def __init__(self, url: str, model: str) -> None:
        self.url = validate_local_agent_url(url.rstrip("/").removesuffix("/v1"))
        self.model = model

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int,
        timeout: float,
    ) -> ModelTurn:
        endpoint = f"{self.url}/v1/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "stream": False,
            "max_tokens": max_tokens,
        }
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0), trust_env=False) as client:
                response = client.post(endpoint, json=payload)
        except httpx.TimeoutException as exc:
            raise LocalAgentError(
                f"Local coding model timed out after {timeout:.0f} seconds."
            ) from exc
        except httpx.RequestError as exc:
            raise LocalAgentError(
                "Local coding model is unreachable at the configured URL. "
                "Start Ollama and check GANTRY_LOCAL_AGENT_URL."
            ) from exc
        if response.status_code == 404:
            raise LocalAgentError(
                f"Local coding model {self.model!r} was not found. "
                "Pull it on Ollama or set GANTRY_LOCAL_AGENT_MODEL."
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise LocalAgentError(
                f"Local coding model request failed with HTTP {response.status_code}."
            ) from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise LocalAgentError("Local coding model returned a response that was not JSON.") from exc
        choices = data.get("choices") or [{}]
        choice = choices[0] if choices else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        output_tokens = int(usage.get("completion_tokens") or 0)
        content = message.get("content") or ""
        return ModelTurn(
            content=str(content),
            tool_calls=_tool_calls_from_message(message),
            output_tokens=output_tokens,
            finish_reason=choice.get("finish_reason"),
        )


def _assistant_message(turn: ModelTurn) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": turn.content or None}
    if turn.tool_calls:
        message["tool_calls"] = [
            {
                "id": call["id"],
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": json.dumps(call["arguments"]),
                },
            }
            for call in turn.tool_calls
        ]
    return message


class LocalAdapter:
    name = "local"

    def __init__(
        self,
        client: LocalModelClient | None = None,
        settings: dict[str, Any] | None = None,
    ) -> None:
        self._client = client
        self._settings = settings

    def _config(self) -> dict[str, Any]:
        return dict(self._settings or local_agent_settings())

    def _model_client(self, config: dict[str, Any]) -> LocalModelClient:
        if self._client is not None:
            return self._client
        return OllamaChatClient(str(config["url"]), str(config["model"]))

    def run_plan(self, task_id: str, prompt: str, worktree_path: str) -> PlanResult:
        validate_task_id(task_id)
        config = self._config()
        if self._client is None:
            validate_local_agent_url(str(config["url"]))
        workspace = prepare_workspace(task_id, worktree_path)
        before = snapshot_workspace(workspace)
        runtime = LocalToolRuntime(
            workspace,
            output_cap=int(config["tool_output_cap"]),
            command_timeout=int(config["command_timeout"]),
        )
        steps, summary = self._run_loop(prompt, runtime, config)
        after = snapshot_workspace(workspace)
        diff = workspace_diff(before, after)
        if not diff.strip():
            raise LocalAgentError("Local agent produced no file changes")
        return PlanResult(
            diff=diff,
            steps=steps,
            summary=summary[:2000],
            adapter=self.name,
        )

    def _run_loop(
        self,
        prompt: str,
        runtime: LocalToolRuntime,
        config: dict[str, Any],
    ) -> tuple[list[str], str]:
        client = self._model_client(config)
        max_steps = int(config["max_steps"])
        timeout = float(config["timeout"])
        deadline = time.monotonic() + timeout
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        steps: list[str] = []
        output_tokens = 0
        max_output = int(config["max_output_tokens"])
        per_call = int(config["max_tokens"])

        for step_no in range(1, max_steps + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LocalAgentError(
                    f"Local agent exceeded the wall-clock budget of {int(timeout)}s"
                )
            turn = client.complete(
                messages,
                TOOL_SCHEMAS,
                max_tokens=min(per_call, max(1, max_output - output_tokens)),
                timeout=remaining,
            )
            output_tokens += max(turn.output_tokens, 0)
            if output_tokens > max_output:
                raise LocalAgentError(
                    f"Local agent exceeded the output token cap of {max_output}"
                )
            messages.append(_assistant_message(turn))
            if not turn.tool_calls:
                note = (turn.content or "").strip() or "model returned no tool calls"
                steps.append(f"step {step_no}: {note[:300]}")
                break
            stop = self._apply_tool_calls(step_no, turn.tool_calls, runtime, messages, steps)
            if stop:
                break
        else:
            raise LocalAgentError(f"Local agent exceeded the step limit of {max_steps}")

        if time.monotonic() > deadline:
            raise LocalAgentError(
                f"Local agent exceeded the wall-clock budget of {int(timeout)}s"
            )
        summary = runtime.finish_summary or "Local agent finished the workspace changes."
        if not runtime.finished:
            steps.append("Agent stopped without calling finish")
        return steps, summary

    def _apply_tool_calls(
        self,
        step_no: int,
        tool_calls: list[dict[str, Any]],
        runtime: LocalToolRuntime,
        messages: list[dict[str, Any]],
        steps: list[str],
    ) -> bool:
        for call in tool_calls:
            result = runtime.execute(call["name"], call["arguments"])
            preview = result.replace("\n", " ")[:180]
            steps.append(f"step {step_no}: {call['name']} — {preview}")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": result,
                }
            )
            if runtime.finished:
                return True
        return False
