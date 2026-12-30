"""Private storage for the raw approved plan patch.

The raw unified diff lives only in ``plan.diff`` (mode 0600) inside a 0700
task directory. Stored previews, logs, and apply records keep masked copies.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import shutil
import threading
from pathlib import Path

from backend.config import DATA_DIR
from backend.services.runner.errors import ApplyError, RunnerError
from backend.services.runner.worktree import validate_task_id

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60
_SWEEP_STOP = threading.Event()
_SWEEP_THREAD: threading.Thread | None = None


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


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def write_plan_diff(task_id: str, diff: str) -> Path:
    root = plan_root()
    _ensure_private_dir(root)
    task_dir = plan_task_dir(task_id)
    _ensure_private_dir(task_dir)
    path = plan_diff_path(task_id)
    tmp = task_dir / f".plan.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, diff.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    return path


def read_plan_diff(task_id: str) -> str:
    path = plan_diff_path(task_id)
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ApplyError("Raw plan patch is missing") from exc
    try:
        data = os.read(fd, os.fstat(fd).st_size + 1)
    finally:
        os.close(fd)
    return data.decode("utf-8")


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


def _unlink_quietly(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
    except OSError:
        return


def sweep_plan_temps() -> None:
    """Remove orphaned raw temp patches left after a crash or SIGKILL."""
    root = plan_root()
    if not root.is_dir():
        return
    for entry in list(root.iterdir()):
        if entry.is_file() and (
            entry.suffix == ".patch" or entry.name.startswith(".plan.")
        ):
            _unlink_quietly(entry)
            continue
        if not entry.is_dir():
            continue
        for leftover in list(entry.iterdir()):
            if leftover.name == "plan.diff":
                continue
            if leftover.suffix == ".patch" or leftover.name.startswith(".plan."):
                _unlink_quietly(leftover)


def sweep_plan_root(svc=None) -> None:
    """Expire previews, delete leftover plan.diff files, and drop temp patches."""
    from backend.services.runner.service import ACTION_TYPE, get_runner_service

    service = svc or get_runner_service()
    live: set[str] = set()
    for preview in service.previews.list():
        if preview.action_type != ACTION_TYPE:
            continue
        task_id = str(preview.payload.get("task_id") or "")
        if preview.is_expired():
            service.discard_expired_plan(preview.preview_id)
            continue
        if preview.state in {"created", "approved"} and task_id:
            live.add(task_id)
    sweep_plan_temps()
    root = plan_root()
    if not root.is_dir():
        return
    for entry in list(root.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name in live:
            continue
        shutil.rmtree(entry, ignore_errors=True)


def _sweep_loop() -> None:
    while not _SWEEP_STOP.wait(SWEEP_INTERVAL_SECONDS):
        try:
            sweep_plan_root()
        except Exception:
            logger.exception("plan root sweep failed")


def start_plan_sweep() -> None:
    """Run one sweep now and keep a periodic timer."""
    global _SWEEP_THREAD
    if (os.getenv("GANTRY_PLAN_SWEEP") or "1").strip() == "0":
        return
    try:
        sweep_plan_root()
    except Exception:
        logger.exception("plan root sweep failed")
    if _SWEEP_THREAD is not None and _SWEEP_THREAD.is_alive():
        return
    _SWEEP_STOP.clear()
    _SWEEP_THREAD = threading.Thread(
        target=_sweep_loop, name="gantry-plan-sweep", daemon=True
    )
    _SWEEP_THREAD.start()


def stop_plan_sweep() -> None:
    _SWEEP_STOP.set()
