"""Sandboxed tools for the local coding-agent adapter.

File tools stay inside the per-task workspace. ``run_command`` accepts only
Python and test argv through an allowlist, never a shell. Tools make no
network calls.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from backend.services.runner.errors import RunnerError
from backend.services.runner.local_workspace import resolve_workspace_path

TOOL_NAMES = ("list_files", "read_file", "write_file", "run_command", "finish")
_ALLOWED_BINARIES = frozenset({"python", "python3", "pytest"})
_ALLOWED_PYTHON_MODULES = frozenset({"pytest", "unittest"})
_ALLOWED_PYTHON_FLAGS = frozenset({"-u", "-B", "-I"})
_MAX_WRITE_BYTES = 256 * 1024
_MAX_READ_BYTES = 256 * 1024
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
                "Run an allowlisted Python or test command in the workspace. "
                "Allowed: python/python3 with a .py file, python -m pytest, "
                "python -m unittest, or pytest. No shell, no network tools."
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


def _cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n[truncated]"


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
    return _validate_python_argv(binary, rest, workspace)


def _validate_pytest_args(args: list[str], workspace: Path) -> None:
    for arg in args:
        if arg.startswith("-"):
            if ".." in arg or arg.startswith("/") or "\\" in arg:
                raise RunnerError(f"pytest argument is not allowed: {arg!r}")
            continue
        if arg.startswith("/") or ".." in Path(arg).parts or "\\" in arg:
            raise RunnerError(f"pytest path escapes the workspace: {arg!r}")
        resolve_workspace_path(workspace, arg, must_exist=False)


def _validate_python_argv(binary: str, rest: list[str], workspace: Path) -> list[str]:
    del binary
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


def command_env(workspace: Path) -> dict[str, str]:
    """Minimal env for allowlisted commands. No tokens, proxies, or host secrets."""
    python_dir = str(Path(sys.executable).resolve().parent)
    return {
        "PATH": f"{python_dir}:/usr/bin:/bin",
        "HOME": str(workspace),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONPATH": str(workspace),
    }


class LocalToolRuntime:
    """Execute local-agent tools against one workspace."""

    def __init__(
        self,
        workspace: Path,
        *,
        output_cap: int = _DEFAULT_OUTPUT_CAP,
        command_timeout: int = _DEFAULT_COMMAND_TIMEOUT,
    ) -> None:
        self.workspace = workspace.resolve()
        self.output_cap = max(256, output_cap)
        self.command_timeout = max(1, command_timeout)
        self.finished = False
        self.finish_summary = ""

    def execute(self, name: str, arguments: dict[str, Any] | None) -> str:
        args = arguments if isinstance(arguments, dict) else {}
        try:
            if name == "list_files":
                result = self._list_files(str(args.get("path") or "."))
            elif name == "read_file":
                result = self._read_file(str(args.get("path") or ""))
            elif name == "write_file":
                result = self._write_file(
                    str(args.get("path") or ""),
                    str(args.get("content") if args.get("content") is not None else ""),
                )
            elif name == "run_command":
                result = self._run_command(args.get("command"))
            elif name == "finish":
                result = self._finish(str(args.get("summary") or ""))
            else:
                raise RunnerError(f"Unknown tool {name!r}")
        except RunnerError as exc:
            result = f"error: {exc}"
        return _cap(result, self.output_cap)

    def _list_files(self, raw: str) -> str:
        target = resolve_workspace_path(self.workspace, raw, must_exist=True)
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
                    resolved = path.resolve()
                    try:
                        resolved.relative_to(self.workspace)
                    except ValueError:
                        continue
                entries.append(prefix + name)
                if len(entries) >= _MAX_LIST_ENTRIES:
                    entries.append("[truncated]")
                    return "\n".join(entries)
        return "\n".join(entries) if entries else "(empty)"

    def _read_file(self, raw: str) -> str:
        target = resolve_workspace_path(
            self.workspace, raw, must_exist=True, allow_directory=False,
        )
        data = target.read_bytes()
        if len(data) > _MAX_READ_BYTES:
            raise RunnerError("File is larger than the read cap")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RunnerError("File is not UTF-8 text") from exc

    def _write_file(self, raw: str, content: str) -> str:
        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_WRITE_BYTES:
            raise RunnerError("Write exceeds the file size cap")
        target = resolve_workspace_path(
            self.workspace, raw, must_exist=False, allow_directory=False,
        )
        if target.exists() and target.is_symlink():
            raise RunnerError(f"Refusing to write through a symlink: {raw!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        resolve_workspace_path(
            self.workspace,
            target.parent.relative_to(self.workspace).as_posix() or ".",
            must_exist=True,
        )
        target.write_text(content, encoding="utf-8")
        rel = target.relative_to(self.workspace).as_posix()
        return f"wrote {rel} ({len(encoded)} bytes)"

    def _run_command(self, raw: Any) -> str:
        argv = validate_command_argv(parse_command(raw), self.workspace)
        try:
            proc = subprocess.run(
                argv,
                cwd=self.workspace,
                capture_output=True,
                text=True,
                timeout=self.command_timeout,
                env=command_env(self.workspace),
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return f"error: command timed out after {self.command_timeout}s"
        except OSError as exc:
            return f"error: command failed to start: {exc}"
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return f"exit {proc.returncode}\n{output}".strip()

    def _finish(self, summary: str) -> str:
        self.finished = True
        self.finish_summary = summary.strip()
        return "finished"
