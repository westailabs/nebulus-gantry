"""Local coding-agent adapter: tool loop against a private Ollama model.

The adapter never writes the git worktree. It copies the worktree into a
unique per-run workspace, lets the model call file tools, then returns a
unified diff plus a step log for the existing preview flow. ``run_command``
is offered only when the verified sandbox self-check passes.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

from backend.services.local_model_url import LocalModelUrlError, validate_local_model_url
from backend.services.redact import redact_text
from backend.services.runner.adapters.base import PlanResult
from backend.services.runner.diffs import make_delete_diff, make_file_diff, refuse_added_secrets
from backend.services.runner.errors import RunnerError
from backend.services.runner.local_tools import LocalToolRuntime, offered_tool_schemas
from backend.services.runner.sandbox import sandbox_limits, sandbox_ready, sandbox_requested, verify_sandbox
from backend.services.runner.local_workspace import (
    cleanup_workspace,
    prepare_workspace,
    snapshot_workspace_entries,
)
from backend.services.runner.worktree import validate_task_id

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_AGENT_URL = "http://localhost:11434"
DEFAULT_LOCAL_AGENT_MODEL = "qwen3.6:27b"
DEFAULT_MAX_STEPS = 30
DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_MAX_TOKENS = 2048
DEFAULT_MAX_OUTPUT_TOKENS = 16384
DEFAULT_TOOL_OUTPUT_CAP = 8000
DEFAULT_MAX_TOOL_CALLS_PER_TURN = 8
MAX_DIFF_BYTES = 512 * 1024

SYSTEM_PROMPT = (
    "You are Gantry's local coding agent. You edit a private workspace for one "
    "task. Scope is static HTML/CSS/JS sites and Python projects. Use only the "
    "provided tools: list_files, read_file, write_file, finish"
    "{command_clause}. Stay inside the workspace. Do not request network access, "
    "git remotes, package installs, or shell commands. When the change is ready, "
    "call finish with a short summary."
)


def system_prompt() -> str:
    if sandbox_ready():
        clause = ", and run_command (sandboxed Python/tests only)"
    else:
        clause = ""
    return SYSTEM_PROMPT.format(command_clause=clause)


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


def validate_local_agent_url(url: str) -> str:
    """Allow only loopback, ollama, or private model hosts."""
    try:
        return validate_local_model_url(url)
    except LocalModelUrlError as exc:
        message = str(exc)
        if "credentials" in message:
            raise LocalAgentError(
                "Local agent URL must not include credentials."
            ) from exc
        if "HTTP" in message:
            raise LocalAgentError(
                "Local agent URL must use HTTP on a local or private host."
            ) from exc
        raise LocalAgentError(
            "Local agent URL must point at loopback, ollama, or a private host."
        ) from exc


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
        "tool_output_cap": _int_env(
            "GANTRY_LOCAL_AGENT_TOOL_OUTPUT_CAP", DEFAULT_TOOL_OUTPUT_CAP, minimum=256,
        ),
        "max_tool_calls_per_turn": _int_env(
            "GANTRY_LOCAL_AGENT_MAX_TOOL_CALLS_PER_TURN",
            DEFAULT_MAX_TOOL_CALLS_PER_TURN,
        ),
        "command_timeout": sandbox_limits()["timeout"],
        "sandbox": sandbox_requested(),
    }


def _refuse_converted_text_files(
    workspace: Path,
    before: dict[str, str],
    after: dict[str, str],
) -> None:
    """Refuse a plan that turns an existing text file into a binary or symlink."""
    for path in before:
        if path in after:
            continue
        target = workspace / path
        if target.is_symlink():
            raise LocalAgentError(
                "Plan would replace an existing text file with a symlink"
            )
        if target.exists():
            raise LocalAgentError(
                "Plan would replace an existing text file with a binary file"
            )


def workspace_diff(before: dict[str, str], after: dict[str, str]) -> str:
    parts: list[str] = []
    for path in sorted(set(before) | set(after)):
        if path not in after:
            parts.append(make_delete_diff(path, before[path]))
        elif path not in before:
            parts.append(make_file_diff(path, None, after[path]))
        elif before[path] != after[path]:
            parts.append(make_file_diff(path, before[path], after[path]))
    diff = "".join(parts)
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise LocalAgentError("Local agent diff exceeds the size cap")
    return diff


def _parse_arguments(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None, "error: tool arguments are not valid JSON"
        if isinstance(parsed, dict):
            return parsed, None
        return None, "error: tool arguments must be an object"
    return None, "error: tool arguments must be an object"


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
        arguments, parse_error = _parse_arguments(function.get("arguments"))
        calls.append(
            {
                "id": str(item.get("id") or f"call_{index + 1}"),
                "name": name,
                "arguments": arguments or {},
                "parse_error": parse_error,
            }
        )
    return calls


def _estimate_output_tokens(content: str, tool_calls: list[dict[str, Any]]) -> int:
    payload = content + json.dumps(tool_calls, default=str)
    if not payload.strip():
        return 0
    return max(1, (len(payload) + 3) // 4)


def _usage_output_tokens(usage: dict[str, Any], content: str, tool_calls: list[dict[str, Any]]) -> int:
    raw = usage.get("completion_tokens")
    if raw is not None and str(raw).strip() != "":
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            pass
    return _estimate_output_tokens(content, tool_calls)


def _redact_for_store(text: str, limit: int) -> str:
    redacted = redact_text(text, byte_cap=max(limit * 4, 256))
    if len(redacted) <= limit:
        return redacted
    return redacted[:limit]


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
        request_timeout = max(0.1, float(timeout))
        try:
            with httpx.Client(
                timeout=httpx.Timeout(request_timeout, connect=min(10.0, request_timeout)),
                trust_env=False,
            ) as client:
                response = client.post(endpoint, json=payload)
        except httpx.TimeoutException as exc:
            raise LocalAgentError(
                f"Local coding model timed out after {request_timeout:.0f} seconds."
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
        content = str(message.get("content") or "")
        tool_calls = _tool_calls_from_message(message)
        return ModelTurn(
            content=content,
            tool_calls=tool_calls,
            output_tokens=_usage_output_tokens(usage, content, tool_calls),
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


def _remaining_budget(deadline: float, timeout: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LocalAgentError(
            f"Local agent exceeded the wall-clock budget of {int(timeout)}s"
        )
    return remaining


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
        if config.get("sandbox") or sandbox_requested():
            verify_sandbox()
        workspace = prepare_workspace(task_id, worktree_path)
        try:
            before, skipped_before = snapshot_workspace_entries(workspace)
            runtime = LocalToolRuntime(
                workspace,
                output_cap=int(config["tool_output_cap"]),
                command_timeout=int(config.get("command_timeout") or 30),
                deadline=time.monotonic() + float(config["timeout"]),
            )
            steps, summary = self._run_loop(prompt, runtime, config)
            after, skipped_after = snapshot_workspace_entries(workspace)
            _refuse_converted_text_files(workspace, before, after)
            skipped = sorted(set(skipped_before) | set(skipped_after))
            if skipped:
                steps.append("skipped non-text files: " + ", ".join(skipped))
            diff = workspace_diff(before, after)
            refuse_added_secrets(diff)
            if not diff.strip():
                raise LocalAgentError("Local agent produced no file changes")
            return PlanResult(
                diff=diff,
                steps=steps,
                summary=_redact_for_store(summary, 2000),
                adapter=self.name,
            )
        finally:
            cleanup_workspace(workspace)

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
            {"role": "system", "content": system_prompt()},
            {"role": "user", "content": prompt},
        ]
        tools = offered_tool_schemas()
        steps: list[str] = []
        output_tokens = 0
        max_output = int(config["max_output_tokens"])
        per_call = int(config["max_tokens"])

        for step_no in range(1, max_steps + 1):
            remaining = _remaining_budget(deadline, timeout)
            turn = client.complete(
                messages,
                tools,
                max_tokens=min(per_call, max(1, max_output - output_tokens)),
                timeout=remaining,
            )
            counted = turn.output_tokens
            if counted <= 0:
                counted = _estimate_output_tokens(turn.content, turn.tool_calls)
            output_tokens += max(counted, 0)
            if output_tokens > max_output:
                raise LocalAgentError(
                    f"Local agent exceeded the output token cap of {max_output}"
                )
            messages.append(_assistant_message(turn))
            if not turn.tool_calls:
                note = (turn.content or "").strip() or "model returned no tool calls"
                steps.append(f"step {step_no}: {_redact_for_store(note, 300)}")
                break
            stop = self._apply_tool_calls(
                step_no, turn.tool_calls, runtime, messages, steps, config, deadline, timeout,
            )
            if stop:
                break
        else:
            raise LocalAgentError(f"Local agent exceeded the step limit of {max_steps}")

        _remaining_budget(deadline, timeout)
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
        config: dict[str, Any],
        deadline: float,
        timeout: float,
    ) -> bool:
        max_calls = int(config.get("max_tool_calls_per_turn") or DEFAULT_MAX_TOOL_CALLS_PER_TURN)
        if len(tool_calls) > max_calls:
            raise LocalAgentError(
                f"Local agent exceeded the per-turn tool call cap of {max_calls}"
            )
        for call in tool_calls:
            _remaining_budget(deadline, timeout)
            if call.get("parse_error"):
                result = str(call["parse_error"])
            else:
                result = runtime.execute(call["name"], call["arguments"])
            stored = _redact_for_store(result, int(config["tool_output_cap"]))
            preview = stored.replace("\n", " ")[:180]
            steps.append(f"step {step_no}: {call['name']} — {preview}")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": stored,
                }
            )
            if runtime.finished:
                return True
        return False
