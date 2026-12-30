"""Per-task scratch workspaces for the local coding-agent adapter.

Tools may only touch files inside ``<root>/<task_id>``. Absolute paths,
``..``, and symlinks that resolve outside that directory are refused.
The git worktree stays read-only; this workspace is the only writable tree
the local adapter uses while planning.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from backend.config import DATA_DIR
from backend.services.runner.errors import RunnerError
from backend.services.runner.worktree import validate_task_id

_SKIP_DIR_NAMES = frozenset({".git"})
_MAX_COPY_FILES = 2000
_MAX_COPY_BYTES = 8 * 1024 * 1024


def local_workspace_root() -> Path:
    """Writable root for per-task local-agent workspaces."""
    explicit = (os.getenv("GANTRY_LOCAL_AGENT_WORKSPACE_ROOT") or "").strip()
    if explicit:
        return Path(explicit)
    if Path("/.dockerenv").exists():
        return Path("/tmp/gantry-local-agent")
    return DATA_DIR / "local-agent-workspaces"


def workspace_path_for(task_id: str, root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else local_workspace_root()
    return base / validate_task_id(task_id)


def _is_within(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def _reject_unsafe_raw_path(raw: str) -> Path:
    text = (raw or "").strip()
    if "\x00" in text or "\\" in text:
        raise RunnerError(f"Path is not allowed: {raw!r}")
    given = Path(text)
    if given.is_absolute() or text.startswith("/"):
        raise RunnerError(f"Absolute paths are not allowed: {raw!r}")
    if ".." in given.parts:
        raise RunnerError(f"Path escapes the workspace: {raw!r}")
    return given


def _reject_escaping_symlinks(root: Path, given: Path, raw: str) -> None:
    current = root
    for part in given.parts:
        current = current / part
        if current.is_symlink() and not _is_within(root, current.resolve()):
            raise RunnerError(f"Symlink escapes the workspace: {raw!r}")


def resolve_workspace_path(
    workspace: Path,
    raw: str,
    *,
    must_exist: bool = False,
    allow_directory: bool = True,
) -> Path:
    """Resolve ``raw`` inside ``workspace`` or raise :class:`RunnerError`."""
    text = (raw or "").strip()
    root = workspace.resolve()
    if not text or text in {".", "./"}:
        if must_exist and not root.exists():
            raise RunnerError("Workspace path does not exist")
        return root
    given = _reject_unsafe_raw_path(raw)
    _reject_escaping_symlinks(root, given, raw)
    resolved = (root / given).resolve()
    if resolved != root and not _is_within(root, resolved):
        raise RunnerError(f"Path escapes the workspace: {raw!r}")
    if must_exist and not resolved.exists():
        raise RunnerError(f"Path does not exist: {raw!r}")
    if not allow_directory and resolved.exists() and resolved.is_dir():
        raise RunnerError(f"Path is a directory: {raw!r}")
    return resolved


def _copy_tree(source: Path, dest: Path) -> None:
    files = 0
    bytes_copied = 0
    source_root = source.resolve()
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name for name in dirnames
            if name not in _SKIP_DIR_NAMES and not (current / name).is_symlink()
        ]
        rel_dir = current.resolve().relative_to(source_root)
        target_dir = dest / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            src = current / name
            if src.is_symlink():
                continue
            if not src.is_file():
                continue
            resolved = src.resolve()
            if not _is_within(source_root, resolved):
                continue
            files += 1
            size = src.stat().st_size
            bytes_copied += size
            if files > _MAX_COPY_FILES or bytes_copied > _MAX_COPY_BYTES:
                raise RunnerError("Worktree is too large to copy into the local workspace")
            shutil.copy2(src, target_dir / name, follow_symlinks=False)


def prepare_workspace(
    task_id: str,
    worktree_path: str,
    *,
    root: str | Path | None = None,
) -> Path:
    """Create a fresh per-task workspace seeded from the read-only worktree."""
    workspace = workspace_path_for(task_id, root)
    base = workspace.parent
    base.mkdir(parents=True, exist_ok=True)
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    source = Path(worktree_path)
    if source.is_dir():
        _copy_tree(source, workspace)
    return workspace.resolve()


def snapshot_workspace(workspace: Path) -> dict[str, str]:
    """Return relative path -> UTF-8 text for regular files in the workspace."""
    root = workspace.resolve()
    files: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name for name in dirnames
            if name not in _SKIP_DIR_NAMES and not (current / name).is_symlink()
        ]
        for name in filenames:
            path = current / name
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve()
            if not _is_within(root, resolved):
                continue
            rel = resolved.relative_to(root).as_posix()
            if rel == ".git" or rel.startswith(".git/"):
                continue
            try:
                files[rel] = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
    return files
