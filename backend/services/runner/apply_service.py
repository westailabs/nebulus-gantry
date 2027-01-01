"""Apply exactly the previewed unified diff to a task worktree, once.

A marker under ``<worktree>/.git/gantry/`` records each applied preview. A
second call for the same preview is a no-op, so replays never touch files.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from backend.services.redact import redact_explicit_secrets
from backend.services.runner.diffs import diff_paths, mask_diff_record
from backend.services.runner.errors import ApplyError
from backend.services.runner.worktree import assert_within_root, validate_task_id

_GIT_TIMEOUT = 30
_apply_lock = threading.Lock()
# git hash-object -t tree /dev/null — the base for a repo with no commits yet.
EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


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


def _intent_path(worktree: Path, preview_id: str) -> Path:
    safe = validate_task_id(preview_id)
    return worktree / ".git" / "gantry" / f"applying-{safe}.json"


def apply_commit_message(preview_id: str) -> str:
    return f"gantry apply {preview_id}"


def already_applied_result(preview_id: str, worktree_path: str) -> ApplyResult | None:
    """Return the durable apply result when this preview was already applied."""
    try:
        worktree = assert_within_root(worktree_path)
        marker = _marker_path(worktree, preview_id)
    except Exception:
        return None
    if not marker.is_file():
        return None
    return _result_from_marker(marker)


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


def _commit_subject(worktree: Path, sha: str) -> str:
    proc = subprocess.run(
        ["git", "log", "-1", "--format=%s", sha],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _blob_at_commit(worktree: Path, sha: str, rel: str) -> bytes | None:
    proc = subprocess.run(
        ["git", "cat-file", "-p", f"{sha}:{rel}"],
        cwd=worktree,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def _tree_hash_at_commit(worktree: Path, sha: str, paths: list[str]) -> str:
    """Hash touched paths as stored in ``sha``, matching ``_tree_hash``."""
    digest = hashlib.sha256()
    for rel in paths:
        digest.update(rel.encode("utf-8") + b"\0")
        blob = _blob_at_commit(worktree, sha, rel)
        if blob is None:
            digest.update(b"absent")
            continue
        hasher = hashlib.sha256()
        hasher.update(blob)
        digest.update(hasher.digest())
    return digest.hexdigest()


def _find_apply_commit(worktree: Path, preview_id: str) -> str | None:
    proc = subprocess.run(
        ["git", "log", "--format=%H%x00%s"],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if proc.returncode != 0:
        return None
    expected = apply_commit_message(preview_id)
    for line in proc.stdout.splitlines():
        sha, _, subject = line.partition("\0")
        if subject == expected and sha:
            return sha
    return None


def _load_marker(marker: Path) -> dict | None:
    if not marker.is_file():
        return None
    raw = marker.read_text(encoding="utf-8").strip()
    if not raw:
        return None
    data = json.loads(raw)
    return data if isinstance(data, dict) else None


def preview_apply_proof_valid(preview_id: str, task_id: str, pending_id: int) -> bool:
    """True when the marker names this pending row and the apply commit matches."""
    try:
        from backend.services.runner.worktree import worktree_path_for

        worktree = worktree_path_for(task_id)
        data = _load_marker(_marker_path(worktree, preview_id))
        if data is None:
            return False
        marker_pending = data.get("pending_id")
        if marker_pending is None or int(marker_pending) != int(pending_id):
            return False
        sha = str(data.get("commit_sha") or "").strip()
        if not _commit_exists(worktree, sha):
            return False
        if _commit_subject(worktree, sha) != apply_commit_message(preview_id):
            return False
        paths = data.get("paths")
        post_hash = str(data.get("post_hash") or "").strip()
        if not isinstance(paths, list) or not post_hash:
            return False
        return _tree_hash_at_commit(worktree, sha, [str(p) for p in paths]) == post_hash
    except Exception:
        return False


def _head_sha(worktree: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=worktree,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _base_sha(worktree: Path) -> str:
    """HEAD commit, or git's empty tree when the repo has no commits yet."""
    return _head_sha(worktree) or EMPTY_TREE_SHA


def _preview_patch(preview_id: str, intent: dict) -> str:
    stored = intent.get("diff")
    if isinstance(stored, str) and stored.strip():
        return stored
    try:
        from backend.services.preview_store import get_preview_store

        preview = get_preview_store().get(preview_id)
        diff = preview.payload.get("diff")
        return diff if isinstance(diff, str) else ""
    except Exception:
        return ""


def _recompute_apply_hash(
    worktree: Path, base_sha: str, diff: str, paths: list[str]
) -> str | None:
    """Apply ``diff`` to ``base_sha`` in a temp worktree and hash the result."""
    head = _head_sha(worktree)
    empty_base = base_sha == EMPTY_TREE_SHA and not head
    if base_sha == EMPTY_TREE_SHA and head:
        return None
    if not diff or (not empty_base and not _commit_exists(worktree, base_sha)):
        return None
    tmp_parent = Path(tempfile.mkdtemp(prefix="gantry-recompute-"))
    tmp = tmp_parent / "tree"
    patch_file = tmp_parent / "preview.patch"
    try:
        patch_file.write_text(diff, encoding="utf-8")
        if empty_base:
            tmp.mkdir()
            init = subprocess.run(
                ["git", "init", "--quiet"],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT,
                check=False,
            )
            if init.returncode != 0:
                return None
        else:
            add = subprocess.run(
                ["git", "worktree", "add", "--detach", str(tmp), base_sha],
                cwd=worktree,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT,
                check=False,
            )
            if add.returncode != 0:
                return None
        applied = _git_apply(tmp, patch_file)
        if applied.returncode != 0:
            return None
        return _tree_hash(tmp, paths)
    finally:
        if not empty_base:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(tmp)],
                cwd=worktree,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT,
                check=False,
            )
        shutil.rmtree(tmp_parent, ignore_errors=True)


def _intent_apply_proven(worktree: Path, preview_id: str, pending_id: int) -> bool:
    """True when recomputed apply tree differs from base and matches worktree/HEAD."""
    intent = _load_marker(_intent_path(worktree, preview_id))
    if intent is None:
        return False
    intent_pending = intent.get("pending_id")
    if intent_pending is None or int(intent_pending) != int(pending_id):
        return False
    paths = intent.get("paths")
    base_sha = str(intent.get("base_sha") or "").strip()
    head = _head_sha(worktree)
    if not head:
        if not base_sha:
            base_sha = EMPTY_TREE_SHA
        if base_sha != EMPTY_TREE_SHA:
            return False
    elif base_sha != head:
        return False
    if not isinstance(paths, list) or not base_sha:
        return False
    path_list = [str(p) for p in paths]
    diff = _preview_patch(preview_id, intent)
    stored_digest = hashlib.sha256(diff.encode("utf-8")).hexdigest() if diff else ""
    expected = str(intent.get("diff_sha256") or "")
    if diff and expected and stored_digest == expected:
        recomputed = _recompute_apply_hash(worktree, base_sha, diff, path_list)
    else:
        recomputed = str(intent.get("post_hash") or "") or None
    if not recomputed:
        return False
    base_hash = _tree_hash_at_commit(worktree, base_sha, path_list)
    if recomputed == base_hash:
        return False
    current = _tree_hash(worktree, path_list)
    head = _head_sha(worktree)
    head_hash = _tree_hash_at_commit(worktree, head, path_list) if head else ""
    return recomputed == current or recomputed == head_hash


def preview_apply_completed(preview_id: str, task_id: str, pending_id: int) -> bool:
    """True when apply is durable even if the marker write did not finish."""
    if preview_apply_proof_valid(preview_id, task_id, pending_id):
        return True
    try:
        from backend.services.runner.worktree import worktree_path_for

        worktree = worktree_path_for(task_id)
        if _find_apply_commit(worktree, preview_id):
            return True
        return _intent_apply_proven(worktree, preview_id, pending_id)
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
            apply_commit_message(preview_id),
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


def _snapshot_paths(worktree: Path, paths: list[str]) -> dict[str, bytes | None]:
    snap: dict[str, bytes | None] = {}
    for rel in paths:
        target = worktree / rel
        if target.is_file() and not target.is_symlink():
            snap[rel] = target.read_bytes()
        else:
            snap[rel] = None
    return snap


def _restore_snapshot(worktree: Path, snap: dict[str, bytes | None]) -> None:
    for rel, data in snap.items():
        target = worktree / rel
        if data is None:
            if target.exists() or target.is_symlink():
                target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _restore_worktree(
    worktree: Path, patch_file: Path, snap: dict[str, bytes | None]
) -> None:
    """Undo a partial apply so the worktree has no leftover changes."""
    _rollback_apply(worktree, patch_file)
    _restore_snapshot(worktree, snap)


def _refuse_binary_targets(worktree: Path, paths: list[str]) -> None:
    for rel in paths:
        target = worktree / rel
        if not target.is_file() or target.is_symlink():
            continue
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise ApplyError(f"Could not read {rel!r} before apply") from exc
        if b"\x00" in data:
            raise ApplyError(f"Refusing to change binary file {rel}")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApplyError(f"Refusing to change non-UTF-8 file {rel}") from exc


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
    _refuse_binary_targets(worktree, paths)
    digest = diff_sha256(diff)
    marker = _marker_path(worktree, preview_id)
    with _apply_lock:
        if marker.is_file():
            result = _result_from_marker(marker)
            if result.diff_sha256 != digest:
                raise ApplyError("Preview was already applied with a different diff")
            return result
        from backend.services.runner.plan_patch import apply_patch_dir

        patch_dir = apply_patch_dir()
        patch_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(patch_dir, 0o700)
        fd, raw_name = tempfile.mkstemp(
            prefix="apply-", suffix=".patch", dir=str(patch_dir)
        )
        try:
            os.write(fd, diff.encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(raw_name, 0o600)
        patch_file = Path(raw_name)
        intent = _intent_path(worktree, preview_id)
        base_sha = _base_sha(worktree)
        snap = _snapshot_paths(worktree, paths)
        try:
            check = _git_apply(worktree, patch_file, "--check")
            if check.returncode != 0:
                raise ApplyError(
                    "Diff does not apply cleanly: "
                    + redact_explicit_secrets(check.stderr.strip()[:500])
                )
            applied = _git_apply(worktree, patch_file)
            if applied.returncode != 0:
                _restore_worktree(worktree, patch_file, snap)
                raise ApplyError(
                    "git apply failed: "
                    + redact_explicit_secrets(applied.stderr.strip()[:500])
                )
            try:
                _assert_paths_inside_worktree(worktree, paths)
                verify = _git_apply(worktree, patch_file, "--check", "--reverse")
                if verify.returncode != 0:
                    raise ApplyError(
                        "Post-apply verification failed: worktree does not match the previewed diff"
                    )
            except ApplyError:
                _restore_worktree(worktree, patch_file, snap)
                raise
            now = datetime.now(timezone.utc).isoformat()
            post_hash = _tree_hash(worktree, paths)
            intent.parent.mkdir(parents=True, exist_ok=True)
            intent.write_text(
                json.dumps(
                    {
                        "preview_id": preview_id,
                        "pending_id": pending_id,
                        "diff_sha256": digest,
                        "diff": mask_diff_record(diff),
                        "base_sha": base_sha,
                        "post_hash": post_hash,
                        "paths": paths,
                        "applied_at": now,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            try:
                commit_sha = _commit_apply(worktree, preview_id)
            except Exception:
                _restore_worktree(worktree, patch_file, snap)
                subprocess.run(
                    ["git", "reset", "--hard", "HEAD"],
                    cwd=worktree,
                    capture_output=True,
                    text=True,
                    timeout=_GIT_TIMEOUT,
                    check=False,
                )
                subprocess.run(
                    ["git", "clean", "-fd"],
                    cwd=worktree,
                    capture_output=True,
                    text=True,
                    timeout=_GIT_TIMEOUT,
                    check=False,
                )
                _restore_snapshot(worktree, snap)
                intent.unlink(missing_ok=True)
                raise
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
            intent.unlink(missing_ok=True)
        finally:
            patch_file.unlink(missing_ok=True)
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
