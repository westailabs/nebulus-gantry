"""Private storage for the raw approved plan patch.

The raw unified diff lives only in ``plan.diff`` (mode 0600) inside a 0700
task directory. Stored previews, logs, and apply records keep masked copies.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from backend.config import DATA_DIR
from backend.services.runner.errors import ApplyError, RunnerError
from backend.services.runner.worktree import validate_task_id


def plan_root() -> Path:
    raw = (os.getenv("GANTRY_PLAN_ROOT") or "").strip()
    if raw:
        return Path(raw)
    return Path(DATA_DIR) / "runner-plans"


def plan_task_dir(task_id: str) -> Path:
    return plan_root() / validate_task_id(task_id)


def plan_diff_path(task_id: str) -> Path:
    return plan_task_dir(task_id) / "plan.diff"


def raw_diff_sha256(diff: str) -> str:
    return hashlib.sha256(diff.encode("utf-8")).hexdigest()


def write_plan_diff(task_id: str, diff: str) -> Path:
    root = plan_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    task_dir = plan_task_dir(task_id)
    task_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(task_dir, 0o700)
    path = plan_diff_path(task_id)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, diff.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    return path


def read_plan_diff(task_id: str) -> str:
    path = plan_diff_path(task_id)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApplyError("Raw plan patch is missing") from exc


def delete_plan_diff(task_id: str | None) -> None:
    if not task_id:
        return
    try:
        path = plan_diff_path(str(task_id))
    except RunnerError:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return
    try:
        path.parent.rmdir()
    except OSError:
        return


def load_checked_plan_diff(task_id: str, expected_sha256: str) -> str:
    raw = read_plan_diff(task_id)
    if raw_diff_sha256(raw) != expected_sha256:
        delete_plan_diff(task_id)
        raise ApplyError("plan.diff content hash mismatch")
    return raw
