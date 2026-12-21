"""Grok CLI adapter: headless plan mode through ``build_cli_command``."""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from backend.config import settings
from backend.services.cli_command_builder import SandboxContext, build_cli_command
from backend.services.runner.adapters.base import PlanResult
from backend.services.runner.errors import RunnerBinaryNotFound, RunnerError
from backend.services.sandbox_contract import FORBIDDEN_WRITE_CREDENTIAL_ENV

DEFAULT_TIMEOUT_SECONDS = 300
_DIFF_KEYS = ("diff", "patch", "unified_diff")
_STEP_KEYS = ("steps", "plan")
_SUMMARY_KEYS = ("summary", "result", "text", "message")
_FENCED_DIFF = re.compile(r"```(?:diff|patch)\n(?P<body>.*?)```", re.DOTALL)


def _first_str(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _parse_json_output(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    if not text:
        raise RunnerError("Grok CLI produced no output")
    try:
        parsed: Any = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
        for line in reversed(text.splitlines()):
            try:
                parsed = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        if parsed is None:
            raise RunnerError("Grok CLI output is not valid JSON") from None
    if isinstance(parsed, list):
        dicts = [p for p in parsed if isinstance(p, dict)]
        merged: dict[str, Any] = {}
        for item in dicts:
            merged.update(item)
        parsed = merged
    if not isinstance(parsed, dict):
        raise RunnerError("Grok CLI JSON output must be an object")
    return parsed


def _normalize_steps(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [line.strip("-* \t") for line in raw.splitlines() if line.strip()]
    if isinstance(raw, list):
        steps: list[str] = []
        for item in raw:
            if isinstance(item, str):
                steps.append(item)
            elif isinstance(item, dict):
                label = _first_str(item, ("title", "step", "description", "text"))
                if label:
                    steps.append(label)
        return steps
    return []


def parse_grok_plan(stdout: str) -> PlanResult:
    """Extract a diff, steps, and summary from ``--output-format json`` stdout."""
    data = _parse_json_output(stdout)
    summary = _first_str(data, _SUMMARY_KEYS)
    diff = _first_str(data, _DIFF_KEYS)
    if not diff:
        for candidate in [summary, *[v for v in data.values() if isinstance(v, str)]]:
            fenced = _FENCED_DIFF.search(candidate)
            if fenced:
                diff = fenced.group("body")
                break
    if not diff.strip():
        raise RunnerError("Grok plan did not include a unified diff")
    steps: list[str] = []
    for key in _STEP_KEYS:
        steps = _normalize_steps(data.get(key))
        if steps:
            break
    if not diff.endswith("\n"):
        diff += "\n"
    return PlanResult(diff=diff, steps=steps, summary=summary[:2000], adapter="grok")


class GrokAdapter:
    name = "grok"

    def __init__(self, binary: str | None = None, timeout: int | None = None) -> None:
        self._binary = binary
        self._timeout = timeout or int(os.getenv("GANTRY_GROK_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS))

    @property
    def binary(self) -> str:
        return self._binary or settings.grok_binary

    def build_argv(self, prompt: str, worktree_path: str) -> list[str]:
        sandbox = SandboxContext(
            sandboxed_worktree=True,
            has_write_credentials=False,
            allowed_mounts=(worktree_path,),
            worktree_path=worktree_path,
        )
        return build_cli_command(
            "grok",
            "plan",
            prompt,
            extra_args=["--output-format", "json"],
            sandbox=sandbox,
            binary=self.binary,
        )

    def run_plan(self, task_id: str, prompt: str, worktree_path: str) -> PlanResult:
        argv = self.build_argv(prompt, worktree_path)
        env = {k: v for k, v in os.environ.items() if k not in FORBIDDEN_WRITE_CREDENTIAL_ENV}
        try:
            proc = subprocess.run(
                argv,
                cwd=worktree_path,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                env=env,
                check=False,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise RunnerBinaryNotFound(
                f"Grok CLI binary {self.binary!r} was not found or is not executable. "
                "Mount the CLI read-only into the runner and set GANTRY_GROK_BINARY to its path."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise RunnerError(f"Grok CLI timed out after {self._timeout}s") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:500]
            raise RunnerError(f"Grok CLI exited with status {proc.returncode}: {detail}")
        return parse_grok_plan(proc.stdout)
