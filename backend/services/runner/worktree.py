"""Per-task writable worktrees under ``GANTRY_WORKTREE_ROOT``.

Workspace source mounts are read-only; the worktree root is the only writable
volume the runner and apply services touch.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from backend.config import settings
from backend.services.runner.errors import RunnerError

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_GIT_TIMEOUT = 30


def worktree_root() -> Path:
    return Path(settings.worktree_root)


def validate_task_id(task_id: str) -> str:
    if not _TASK_ID_RE.match(task_id or ""):
        raise RunnerError(f"Invalid task id: {task_id!r}")
    return task_id


def worktree_path_for(task_id: str, root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else worktree_root()
    return base / validate_task_id(task_id)


def assert_within_root(path: str | Path, root: str | Path | None = None) -> Path:
    """Resolve ``path`` and require it to live strictly inside the worktree root."""
    base = (Path(root) if root is not None else worktree_root()).resolve()
    resolved = Path(path).resolve()
    if resolved == base or base not in resolved.parents:
        raise RunnerError(f"Worktree path {resolved} is outside the worktree root")
    return resolved


def _git(args: list[str], cwd: Path) -> None:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=_GIT_TIMEOUT, check=False,
    )
    if proc.returncode != 0:
        raise RunnerError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")


def get_or_create_worktree(
    task_id: str,
    *,
    root: str | Path | None = None,
    source: str | Path | None = None,
) -> Path:
    """Return the task's worktree, creating it on first use.

    Only gantry-apply may call this (api/runner mount the worktree root
    read-only). With ``source`` (a read-only git checkout) the worktree is a
    local clone of it; otherwise an empty git repository. The source is never
    written.
    """
    path = worktree_path_for(task_id, root)
    if (path / ".git").exists():
        return path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if source is not None and Path(source).is_dir():
        _git(["clone", "--quiet", "--no-hardlinks", str(source), str(path)], path.parent)
    else:
        path.mkdir(parents=True, exist_ok=True)
        _git(["init", "--quiet"], path)
    return path.resolve()


def remove_worktree(task_id: str, *, root: str | Path | None = None) -> None:
    """Delete a task worktree directory (apply-only writer)."""
    import shutil

    path = worktree_path_for(task_id, root)
    # Refuse to remove anything outside the configured root.
    assert_within_root(path, root)
    if path.exists():
        shutil.rmtree(path)
