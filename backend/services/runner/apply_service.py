"""Apply exactly the previewed unified diff to a task worktree, once.

A marker under ``<worktree>/.git/gantry/`` records each applied preview. A
second call for the same preview is a no-op, so replays never touch files.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from backend.services.runner.diffs import diff_paths
from backend.services.runner.errors import ApplyError
from backend.services.runner.worktree import assert_within_root, validate_task_id

_GIT_TIMEOUT = 30
_apply_lock = threading.Lock()


@dataclass
class ApplyResult:
    preview_id: str
    applied: bool
    already_applied: bool
    diff_sha256: str
    post_hash: str
    paths: list[str]
    applied_at: str

    def to_dict(self) -> dict:
        return asdict(self)


def diff_sha256(diff: str) -> str:
    return hashlib.sha256(diff.encode("utf-8")).hexdigest()


def _marker_path(worktree: Path, preview_id: str) -> Path:
    safe = validate_task_id(preview_id)
    return worktree / ".git" / "gantry" / f"applied-{safe}.json"


def preview_apply_marker_exists(preview_id: str, task_id: str) -> bool:
    """True when the durable worktree apply marker for this preview exists."""
    try:
        from backend.services.runner.worktree import worktree_path_for

        marker = _marker_path(worktree_path_for(task_id), preview_id)
        return marker.is_file()
    except Exception:
        return False


def _commit_exists(worktree: Path, sha: str) -> bool:
    if not sha or any(ch not in "0123456789abcdef" for ch in sha.lower()) or len(sha) < 7:
        return False
    proc = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    return proc.returncode == 0


def preview_apply_proof_valid(preview_id: str, task_id: str, pending_id: int) -> bool:
    """True when the marker names this pending row and its commit exists."""
    try:
        from backend.services.runner.worktree import worktree_path_for

        worktree = worktree_path_for(task_id)
        marker = _marker_path(worktree, preview_id)
        if not marker.is_file():
            return False
        raw = marker.read_text(encoding="utf-8").strip()
        if not raw:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict):
            return False
        marker_pending = data.get("pending_id")
        if marker_pending is None or int(marker_pending) != int(pending_id):
            return False
        sha = str(data.get("commit_sha") or "").strip()
        return _commit_exists(worktree, sha)
    except Exception:
        return False


def _commit_apply(worktree: Path, preview_id: str) -> str:
    subprocess.run(
        ["git", "add", "-A"],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    proc = subprocess.run(
        [
            "git",
            "-c",
            "user.email=gantry-apply@local",
            "-c",
            "user.name=gantry-apply",
            "commit",
            "--allow-empty",
            "-m",
            f"gantry apply {preview_id}",
        ],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if proc.returncode != 0:
        raise ApplyError(
            f"Failed to commit apply proof: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=worktree, text=True, timeout=_GIT_TIMEOUT
    ).strip()
    return sha


def _git_apply(worktree: Path, patch_file: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "apply", "--whitespace=nowarn", *extra, str(patch_file)],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )


def _tree_hash(worktree: Path, paths: list[str]) -> str:
    """Hash touched paths without following symlinks (O_NOFOLLOW / lstat)."""
    digest = hashlib.sha256()
    for rel in paths:
        digest.update(rel.encode("utf-8") + b"\0")
        target = worktree / rel
        try:
            st = target.lstat()
        except FileNotFoundError:
            digest.update(b"absent")
            continue
        if stat_is_symlink(st) or not stat_is_regular(st):
            digest.update(b"special")
            continue
        flags = getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(target), os.O_RDONLY | flags)
        except OSError:
            digest.update(b"unreadable")
            continue
        try:
            # Hash the full file contents (R2-8), not only the first 1 MiB.
            hasher = hashlib.sha256()
            while True:
                chunk = os.read(fd, 1 << 20)
                if not chunk:
                    break
                hasher.update(chunk)
            digest.update(hasher.digest())
        finally:
            os.close(fd)
    return digest.hexdigest()


def stat_is_symlink(st: os.stat_result) -> bool:
    import stat as statmod

    return statmod.S_ISLNK(st.st_mode)


def stat_is_regular(st: os.stat_result) -> bool:
    import stat as statmod

    return statmod.S_ISREG(st.st_mode)


def _assert_paths_inside_worktree(worktree: Path, paths: list[str]) -> None:
    """Fail if any touched path's realpath escapes the worktree (symlink escape)."""
    root = worktree.resolve()
    for rel in paths:
        target = worktree / rel
        if target.is_symlink():
            raise ApplyError(
                f"Post-apply path {rel!r} is a symlink "
                "(symlinks and special files are refused)"
            )
        if not target.exists():
            continue
        if not target.is_file():
            raise ApplyError(
                f"Post-apply path {rel!r} is not a regular file "
                "(symlinks and special files are refused)"
            )
        real = target.resolve(strict=True)
        if root not in real.parents and real != root:
            raise ApplyError(
                f"Post-apply path {rel!r} resolved outside the worktree root"
            )


def _rollback_apply(worktree: Path, patch_file: Path) -> None:
    _git_apply(worktree, patch_file, "--reverse")


def apply_diff(
    preview_id: str,
    diff: str,
    worktree_path: str,
    *,
    root: str | Path | None = None,
    pending_id: int | None = None,
) -> ApplyResult:
    """Apply ``diff`` to ``worktree_path`` exactly once for ``preview_id``.

    Raises :class:`ApplyError`/``InvalidDiffError`` without modifying files when
    the diff is invalid or does not apply cleanly. After apply, every touched
    path must resolve to a regular file inside the worktree; otherwise the
    patch is reversed and the call fails.
    """
    paths = diff_paths(diff)
    worktree = assert_within_root(worktree_path, root)
    if not (worktree / ".git").exists():
        raise ApplyError(f"Worktree {worktree} is not initialised")
    digest = diff_sha256(diff)
    marker = _marker_path(worktree, preview_id)
    with _apply_lock:
        if marker.is_file():
            result = _result_from_marker(marker)
            if result.diff_sha256 != digest:
                raise ApplyError("Preview was already applied with a different diff")
            return result
        with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False, encoding="utf-8") as fh:
            fh.write(diff)
            patch_file = Path(fh.name)
        try:
            check = _git_apply(worktree, patch_file, "--check")
            if check.returncode != 0:
                raise ApplyError(f"Diff does not apply cleanly: {check.stderr.strip()[:500]}")
            applied = _git_apply(worktree, patch_file)
            if applied.returncode != 0:
                raise ApplyError(f"git apply failed: {applied.stderr.strip()[:500]}")
            try:
                _assert_paths_inside_worktree(worktree, paths)
                verify = _git_apply(worktree, patch_file, "--check", "--reverse")
                if verify.returncode != 0:
                    raise ApplyError(
                        "Post-apply verification failed: worktree does not match the previewed diff"
                    )
            except ApplyError:
                _rollback_apply(worktree, patch_file)
                raise
        finally:
            patch_file.unlink(missing_ok=True)
        now = datetime.now(timezone.utc).isoformat()
        post_hash = _tree_hash(worktree, paths)
        commit_sha = _commit_apply(worktree, preview_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps(
                {
                    "preview_id": preview_id,
                    "pending_id": pending_id,
                    "diff_sha256": digest,
                    "post_hash": post_hash,
                    "commit_sha": commit_sha,
                    "paths": paths,
                    "applied_at": now,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return ApplyResult(
            preview_id=preview_id,
            applied=True,
            already_applied=False,
            diff_sha256=digest,
            post_hash=post_hash,
            paths=paths,
            applied_at=now,
        )


def _result_from_marker(marker: Path) -> ApplyResult:
    data = json.loads(marker.read_text(encoding="utf-8"))
    return ApplyResult(
        preview_id=data["preview_id"],
        applied=False,
        already_applied=True,
        diff_sha256=data["diff_sha256"],
        post_hash=data["post_hash"],
        paths=list(data["paths"]),
        applied_at=data["applied_at"],
    )
