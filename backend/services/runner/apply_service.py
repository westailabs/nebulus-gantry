"""Apply exactly the previewed unified diff to a task worktree, once.

A marker under ``<worktree>/.git/gantry/`` records each applied preview. A
second call for the same preview is a no-op, so replays never touch files.
"""
from __future__ import annotations

import hashlib
import json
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
    """Hash the current content of the touched paths (missing files hash as absent)."""
    digest = hashlib.sha256()
    for rel in paths:
        digest.update(rel.encode("utf-8") + b"\0")
        target = worktree / rel
        if target.is_file():
            digest.update(hashlib.sha256(target.read_bytes()).digest())
        else:
            digest.update(b"absent")
    return digest.hexdigest()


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


def apply_diff(preview_id: str, diff: str, worktree_path: str, *, root: str | Path | None = None) -> ApplyResult:
    """Apply ``diff`` to ``worktree_path`` exactly once for ``preview_id``.

    Raises :class:`ApplyError`/``InvalidDiffError`` without modifying files when
    the diff is invalid or does not apply cleanly. Verification after apply:
    the diff must be reversible against the result and the touched-path hash is
    stored in the marker.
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
            verify = _git_apply(worktree, patch_file, "--check", "--reverse")
            if verify.returncode != 0:
                raise ApplyError("Post-apply verification failed: worktree does not match the previewed diff")
        finally:
            patch_file.unlink(missing_ok=True)
        now = datetime.now(timezone.utc).isoformat()
        post_hash = _tree_hash(worktree, paths)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps(
                {
                    "preview_id": preview_id,
                    "diff_sha256": digest,
                    "post_hash": post_hash,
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
