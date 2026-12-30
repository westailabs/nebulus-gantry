"""File tools for the local coding-agent adapter.

This chunk exposes list/read/write/finish only. Command execution waits for
the phase 2.2 sandbox. Tools stay inside the per-run workspace and make no
network calls of their own.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from backend.services.redact import redact_text
from backend.services.runner.errors import RunnerError
from backend.services.runner.local_workspace import (
    MAX_FILE_BYTES,
    resolve_workspace_path,
)

TOOL_NAMES = ("list_files", "read_file", "write_file", "finish")
_MAX_LIST_ENTRIES = 500
_DEFAULT_OUTPUT_CAP = 8000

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
    ) -> None:
        self.workspace = workspace.resolve()
        self.output_cap = max(256, output_cap)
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
        size = target.stat().st_size
        if size > MAX_FILE_BYTES:
            raise RunnerError("File is larger than the read cap")
        data = target.read_bytes()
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
        if target.exists() and target.is_symlink():
            raise RunnerError(f"Refusing to write through a symlink: {raw!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        parent_rel = target.parent.relative_to(self.workspace).as_posix()
        resolve_workspace_path(
            self.workspace,
            parent_rel if parent_rel != "." else ".",
            must_exist=True,
            allow_workspace_root=True,
        )
        target.write_text(text, encoding="utf-8")
        rel = target.relative_to(self.workspace).as_posix()
        return f"wrote {rel} ({len(encoded)} bytes)"

    def _finish(self, summary: str) -> str:
        self.finished = True
        self.finish_summary = redact_text(summary.strip(), byte_cap=2000)
        return "finished"
