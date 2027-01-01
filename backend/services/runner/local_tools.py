"""Tools for the local coding-agent adapter.

File tools stay inside the per-run workspace. ``run_command`` is offered only
when the verified sandbox is enabled. Tools make no network calls of their own.
"""
from __future__ import annotations

import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any

from backend.services.redact import redact_text
from backend.services.runner.errors import RunnerError
from backend.services.runner.local_workspace import (
    MAX_FILE_BYTES,
    read_regular_bytes,
    resolve_workspace_path,
    write_regular_text,
)
from backend.services.runner.sandbox import sandbox_ready, run_sandboxed

FILE_TOOL_NAMES = ("list_files", "read_file", "write_file", "finish")
TOOL_NAMES = FILE_TOOL_NAMES
_ALLOWED_BINARIES = frozenset({"python", "python3", "pytest"})
_ALLOWED_PYTHON_MODULES = frozenset({"pytest", "unittest"})
_ALLOWED_PYTHON_FLAGS = frozenset({"-u", "-B", "-I"})
_MAX_LIST_ENTRIES = 500
_DEFAULT_OUTPUT_CAP = 8000
_DEFAULT_COMMAND_TIMEOUT = 30

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories under a workspace-relative path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Workspace-relative directory. Default '.'.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file from the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative file path."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write a UTF-8 text file in the workspace, creating parent folders.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "Run an allowlisted Python or test command in the verified sandbox. "
                "Allowed: python/python3 with a .py file, python -m pytest, "
                "python -m unittest, or pytest. No shell, no network."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "description": "Argv list or a single command string.",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Stop the agent loop and present the workspace diff for preview.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                },
            },
        },
    },
]


def offered_tool_names() -> tuple[str, ...]:
    if sandbox_ready():
        return ("list_files", "read_file", "write_file", "run_command", "finish")
    return FILE_TOOL_NAMES


def offered_tool_schemas() -> list[dict[str, Any]]:
    names = set(offered_tool_names())
    return [schema for schema in TOOL_SCHEMAS if schema["function"]["name"] in names]


def parse_command(raw: Any) -> list[str]:
    if isinstance(raw, list):
        argv = [str(item) for item in raw]
    elif isinstance(raw, str):
        argv = shlex.split(raw)
    else:
        raise RunnerError("run_command requires a command string or argv list")
    if not argv:
        raise RunnerError("run_command requires a non-empty command")
    return argv


def _looks_like_path(arg: str) -> bool:
    return arg.startswith(("/", "./", "../")) or "/" in arg or arg.endswith(".py")


def validate_command_argv(argv: list[str], workspace: Path) -> list[str]:
    """Return a safe argv or raise :class:`RunnerError`."""
    binary = argv[0]
    if binary not in _ALLOWED_BINARIES:
        raise RunnerError(
            f"Command {binary!r} is not allowlisted; "
            "only python, python3, and pytest may run"
        )
    rest = argv[1:]
    if binary == "pytest":
        _validate_pytest_args(rest, workspace)
        return [sys.executable, "-m", "pytest", *rest]
    return _validate_python_argv(rest, workspace)


def _validate_pytest_args(args: list[str], workspace: Path) -> None:
    for arg in args:
        if arg.startswith("-"):
            if (
                ".." in arg
                or arg.startswith("/")
                or "\\" in arg
                or "/" in arg
                or arg.split("=", 1)[0] in {"--basetemp", "--rootdir", "--confcutdir"}
            ):
                raise RunnerError(f"pytest argument is not allowed: {arg!r}")
            continue
        if arg.startswith("/") or ".." in Path(arg).parts or "\\" in arg:
            raise RunnerError(f"pytest path escapes the workspace: {arg!r}")
        resolve_workspace_path(workspace, arg, must_exist=False)


def _validate_python_argv(rest: list[str], workspace: Path) -> list[str]:
    flags: list[str] = []
    index = 0
    while index < len(rest) and rest[index].startswith("-") and rest[index] != "-m":
        flag = rest[index]
        if flag in {"-c", "-"}:
            raise RunnerError("python -c and stdin programs are not allowlisted")
        if flag not in _ALLOWED_PYTHON_FLAGS:
            raise RunnerError(f"python flag is not allowlisted: {flag!r}")
        flags.append(flag)
        index += 1
    remaining = rest[index:]
    if remaining[:1] == ["-m"]:
        if len(remaining) < 2:
            raise RunnerError("python -m requires a module name")
        module = remaining[1]
        if module not in _ALLOWED_PYTHON_MODULES:
            raise RunnerError(
                f"python -m {module} is not allowlisted; only pytest and unittest may run"
            )
        extra = remaining[2:]
        _validate_pytest_args(extra, workspace)
        return [sys.executable, *flags, "-m", module, *extra]
    if not remaining:
        raise RunnerError("python requires a workspace .py file, -m pytest, or -m unittest")
    script = remaining[0]
    if script.startswith("-"):
        raise RunnerError(f"python argument is not allowlisted: {script!r}")
    if not script.endswith(".py"):
        raise RunnerError("python may only run a workspace .py file")
    resolve_workspace_path(workspace, script, must_exist=True, allow_directory=False)
    for arg in remaining[1:]:
        if arg.startswith("/") or ".." in Path(arg).parts or "\\" in arg:
            raise RunnerError(f"Command argument escapes the workspace: {arg!r}")
        if _looks_like_path(arg):
            resolve_workspace_path(workspace, arg, must_exist=False)
    return [sys.executable, *flags, *remaining]


def _cap(text: str, limit: int) -> str:
    redacted = redact_text(text, byte_cap=max(limit, 256))
    if len(redacted) <= limit:
        return redacted
    return redacted[:limit] + "\n[truncated]"


class LocalToolRuntime:
    """Execute local-agent file tools against one workspace."""

    def __init__(
        self,
        workspace: Path,
        *,
        output_cap: int = _DEFAULT_OUTPUT_CAP,
        command_timeout: int = _DEFAULT_COMMAND_TIMEOUT,
        deadline: float | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.output_cap = max(256, output_cap)
        self.command_timeout = max(1, command_timeout)
        self.deadline = deadline
        self.finished = False
        self.finish_summary = ""

    def execute(self, name: str, arguments: dict[str, Any] | None) -> str:
        if arguments is None:
            args: dict[str, Any] = {}
        elif isinstance(arguments, dict):
            args = arguments
        else:
            return _cap("error: tool arguments must be an object", self.output_cap)
        try:
            if name == "list_files":
                result = self._list_files(str(args.get("path") or "."))
            elif name == "read_file":
                result = self._read_file(args.get("path"))
            elif name == "write_file":
                result = self._write_file(args.get("path"), args.get("content"))
            elif name == "run_command":
                result = self._run_command(args.get("command"))
            elif name == "finish":
                result = self._finish(str(args.get("summary") or ""))
            else:
                raise RunnerError(f"Unknown tool {name!r}")
        except RunnerError as exc:
            result = f"error: {exc}"
        except (OSError, TypeError, ValueError) as exc:
            result = f"error: {exc}"
        return _cap(result, self.output_cap)

    def _list_files(self, raw: str) -> str:
        target = resolve_workspace_path(
            self.workspace, raw, must_exist=True, allow_workspace_root=True,
        )
        if target.is_file():
            rel = target.relative_to(self.workspace).as_posix()
            return rel or "."
        entries: list[str] = []
        for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
            current = Path(dirpath)
            dirnames[:] = sorted(
                name for name in dirnames
                if name != ".git" and not (current / name).is_symlink()
            )
            rel_dir = current.relative_to(self.workspace).as_posix()
            prefix = "" if rel_dir == "." else rel_dir + "/"
            for name in sorted(filenames):
                path = current / name
                if path.is_symlink():
                    continue
                entries.append(prefix + name)
                if len(entries) >= _MAX_LIST_ENTRIES:
                    entries.append("[truncated]")
                    return "\n".join(entries)
        return "\n".join(entries) if entries else "(empty)"

    def _read_file(self, raw: Any) -> str:
        if not isinstance(raw, str) or not raw.strip() or raw.strip() in {".", "./"}:
            raise RunnerError("read_file requires a workspace-relative file path")
        target = resolve_workspace_path(
            self.workspace, raw, must_exist=True, allow_directory=False,
        )
        data = read_regular_bytes(target, MAX_FILE_BYTES)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RunnerError("File is not UTF-8 text") from exc

    def _write_file(self, raw: Any, content: Any) -> str:
        if not isinstance(raw, str) or not raw.strip() or raw.strip() in {".", "./"}:
            raise RunnerError("write_file requires a workspace-relative file path")
        if content is None:
            text = ""
        elif isinstance(content, str):
            text = content
        else:
            raise RunnerError("write_file content must be a string")
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            raise RunnerError("Write exceeds the file size cap")
        target = resolve_workspace_path(
            self.workspace, raw, must_exist=False, allow_directory=False,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        parent_rel = target.parent.relative_to(self.workspace).as_posix()
        resolve_workspace_path(
            self.workspace,
            parent_rel if parent_rel != "." else ".",
            must_exist=True,
            allow_workspace_root=True,
        )
        write_regular_text(target, text)
        rel = target.relative_to(self.workspace).as_posix()
        return f"wrote {rel} ({len(encoded)} bytes)"

    def _run_command(self, raw: Any) -> str:
        if not sandbox_ready():
            raise RunnerError("run_command is unavailable until the sandbox self-check passes")
        argv = validate_command_argv(parse_command(raw), self.workspace)
        timeout = float(self.command_timeout)
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise RunnerError("sandbox command timed out")
            timeout = min(timeout, remaining)
        return run_sandboxed(
            argv,
            self.workspace,
            timeout=timeout,
            output_cap=self.output_cap,
        )

    def _finish(self, summary: str) -> str:
        self.finished = True
        self.finish_summary = redact_text(summary.strip(), byte_cap=2000)
        return "finished"
