"""Private storage for the raw approved plan patch.

The raw unified diff lives only in ``plan.diff`` (mode 0600) inside a 0700
task directory. Stored previews, logs, and apply records keep masked copies.
The owner deletes its own plan on success, reject, or failure. The sweep is
only a crash backstop and is purely age-based.
"""
from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import secrets
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from backend.config import DATA_DIR
from backend.services.preview_store import get_preview_ttl_seconds
from backend.services.runner.errors import ApplyError, RunnerError
from backend.services.runner.worktree import validate_task_id

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60
APPLY_PATCH_DIRNAME = ".apply-patches"
LOCK_NAME = "applying.lock"
_SWEEP_STOP = threading.Event()
_SWEEP_THREAD: threading.Thread | None = None


def plan_root() -> Path:
    raw = (os.getenv("GANTRY_PLAN_ROOT") or "").strip()
    if raw:
        return Path(raw)
    return Path(DATA_DIR) / "runner-plans"


def apply_patch_dir() -> Path:
    return plan_root() / APPLY_PATCH_DIRNAME


def sweep_age_seconds() -> int:
    ttl = get_preview_ttl_seconds()
    return max(2 * ttl, ttl + 600)


def plan_task_dir(task_id: str) -> Path:
    return plan_root() / validate_task_id(task_id)


def plan_diff_path(task_id: str) -> Path:
    return plan_task_dir(task_id) / "plan.diff"


def raw_diff_sha256(diff: str) -> str:
    return hashlib.sha256(diff.encode("utf-8")).hexdigest()


def _root_real() -> Path:
    root = plan_root()
    _ensure_private_dir(root)
    return Path(os.path.realpath(root))


def _inside_root(path: Path) -> bool:
    try:
        real = Path(os.path.realpath(path))
        real.relative_to(_root_real())
    except (OSError, ValueError):
        return False
    return True


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except OSError:
        return None


def write_plan_diff(task_id: str, diff: str) -> Path:
    root = plan_root()
    _ensure_private_dir(root)
    task_dir = plan_task_dir(task_id)
    existing = _lstat(task_dir)
    if existing is not None and stat.S_ISLNK(existing.st_mode):
        raise ApplyError("Plan directory must not be a symlink")
    _ensure_private_dir(task_dir)
    if not _inside_root(task_dir):
        raise ApplyError("Plan directory escaped the plan root")
    path = plan_diff_path(task_id)
    tmp = task_dir / f".plan.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, diff.encode("utf-8"))
        os.fchmod(fd, 0o600)
        os.close(fd)
        fd = -1
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        return path
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_plan_diff(task_id: str) -> str:
    path = plan_diff_path(task_id)
    if not _inside_root(path.parent):
        raise ApplyError("Raw plan patch is missing")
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


def _unlink_nofollow(path: Path) -> None:
    info = _lstat(path)
    if info is None:
        return
    if stat.S_ISLNK(info.st_mode) or stat.S_ISREG(info.st_mode):
        try:
            os.unlink(path)
        except OSError:
            return


def delete_plan_diff(task_id: str | None) -> None:
    if not task_id:
        return
    try:
        task_dir = plan_task_dir(str(task_id))
    except RunnerError:
        return
    info = _lstat(task_dir)
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    if not _inside_root(task_dir):
        return
    _unlink_nofollow(task_dir / "plan.diff")
    _unlink_nofollow(task_dir / LOCK_NAME)
    try:
        for leftover in os.listdir(task_dir):
            if leftover.startswith(".plan.") and leftover.endswith(".tmp"):
                _unlink_nofollow(task_dir / leftover)
    except OSError:
        return
    try:
        os.rmdir(task_dir)
    except OSError:
        return


def load_checked_plan_diff(task_id: str, expected_sha256: str) -> str:
    raw = read_plan_diff(task_id)
    if raw_diff_sha256(raw) != expected_sha256:
        delete_plan_diff(task_id)
        raise ApplyError("plan.diff content hash mismatch")
    return raw


def _task_locked(task_dir: Path) -> bool:
    lock_path = task_dir / LOCK_NAME
    info = _lstat(lock_path)
    if info is None:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return True
    try:
        fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return False


@contextmanager
def hold_apply_lock(task_id: str) -> Iterator[None]:
    """Hold an exclusive apply lock for ``task_id`` until the caller finishes."""
    task_dir = plan_task_dir(task_id)
    info = _lstat(task_dir)
    if info is None:
        _ensure_private_dir(task_dir)
    elif stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ApplyError("Plan directory must not be a symlink")
    if not _inside_root(task_dir):
        raise ApplyError("Plan directory escaped the plan root")
    lock_path = task_dir / LOCK_NAME
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _entry_mtime(path: Path) -> float:
    info = _lstat(path)
    if info is None:
        return 0.0
    return float(info.st_mtime)


def sweep_plan_temps() -> None:
    """Remove leftover ``.plan.*.tmp`` files. Apply patches live elsewhere."""
    root = plan_root()
    if _lstat(root) is None:
        return
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        if name == APPLY_PATCH_DIRNAME:
            continue
        task_dir = root / name
        info = _lstat(task_dir)
        if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            continue
        if not _inside_root(task_dir):
            continue
        try:
            leftovers = os.listdir(task_dir)
        except OSError:
            continue
        for leftover in leftovers:
            if leftover.startswith(".plan.") and leftover.endswith(".tmp"):
                _unlink_nofollow(task_dir / leftover)


def sweep_plan_root(svc=None) -> None:
    """Delete unlocked plan files older than the TTL safety margin.

    ``svc`` is ignored. Liveness is never taken from the in-memory preview
    store, which is per process.
    """
    del svc
    sweep_plan_temps()
    root = plan_root()
    if _lstat(root) is None:
        return
    cutoff = sweep_age_seconds()
    now = time.time()
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        if name == APPLY_PATCH_DIRNAME:
            continue
        task_dir = root / name
        info = _lstat(task_dir)
        if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            continue
        if not _inside_root(task_dir):
            continue
        if _task_locked(task_dir):
            continue
        plan = task_dir / "plan.diff"
        stamp = _entry_mtime(plan) if _lstat(plan) is not None else float(info.st_mtime)
        if now - stamp < cutoff:
            continue
        try:
            validate_task_id(name)
        except RunnerError:
            continue
        delete_plan_diff(name)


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
