"""Grok CLI adapter: headless plan mode through ``build_cli_command``."""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from backend.config import settings
from backend.services.cli_command_builder import SandboxContext, build_cli_command
from backend.services.redact import redact_text
from backend.services.runner.adapters.base import PlanResult
from backend.services.runner.errors import RunnerBinaryNotFound, RunnerError
from backend.services.sandbox_contract import FORBIDDEN_WRITE_CREDENTIAL_ENV

DEFAULT_TIMEOUT_SECONDS = 300
_DIFF_KEYS = ("diff", "patch", "unified_diff")
_STEP_KEYS = ("steps", "plan")
_SUMMARY_KEYS = ("summary", "result", "text", "message")
_FENCED_DIFF = re.compile(r"```(?:diff|patch)\n(?P<body>.*?)```", re.DOTALL)

# Explicit allow-list only — never pass through os.environ wholesale (P20-1 / B4).
_GROK_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
        "TERM",
        "TMPDIR",
        "TMP",
        "TEMP",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        # Grok / xAI CLI config + auth (names only; values come from the host env).
        "GROK_API_KEY",
        "GROK_CONFIG",
        "GROK_CONFIG_DIR",
        "GROK_HOME",
        "XAI_API_KEY",
        "XAI_BASE_URL",
    }
)


def grok_subprocess_env(source: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal env for the Grok CLI (allow-listed keys only)."""
    src = source if source is not None else os.environ
    env: dict[str, str] = {}
    for key in _GROK_ENV_ALLOWLIST:
        if key in FORBIDDEN_WRITE_CREDENTIAL_ENV:
            continue
        value = src.get(key)
        if value is not None and value != "":
            env[key] = value
    # Never forward Gantry internal tokens even if somehow allow-listed later.
    for banned in (
        "GANTRY_INTERNAL_TOKEN",
        "GANTRY_RUNNER_TOKEN",
        "GANTRY_APPLY_TOKEN",
        "SECRET_KEY",
    ):
        env.pop(banned, None)
    if "PATH" not in env:
        env["PATH"] = "/usr/bin:/bin"
    if "HOME" not in env:
        env["HOME"] = "/tmp"
    return env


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
        env = grok_subprocess_env()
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
            detail = redact_text((proc.stderr or proc.stdout or "").strip())
            raise RunnerError(f"Grok CLI exited with status {proc.returncode}: {detail}")
        return parse_grok_plan(proc.stdout)
