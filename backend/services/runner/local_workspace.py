"""Per-run scratch workspaces for the local coding-agent adapter.

Each plan gets its own ``tempfile.mkdtemp`` directory under the configurable
root. Tools may only touch files inside that directory. Absolute paths,
``..``, ``.git``, dead or escaping symlinks, hard links, FIFOs, and other
non-regular files are refused. The git worktree stays read-only.
"""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path

from backend.config import DATA_DIR
from backend.services.runner.errors import RunnerError
from backend.services.runner.worktree import validate_task_id

_SKIP_DIR_NAMES = frozenset({".git"})
_SECRET_FILE_NAMES = frozenset({
    ".env",
    ".envrc",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "secrets.json",
    ".netrc",
})
_SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".env")
_MAX_COPY_FILES = 2000
_MAX_COPY_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_FILES = 2000
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 256 * 1024


def local_workspace_root() -> Path:
    """Writable root for local-agent scratch workspaces."""
    explicit = (os.getenv("GANTRY_LOCAL_AGENT_WORKSPACE_ROOT") or "").strip()
    if explicit:
        return Path(explicit)
    if Path("/.dockerenv").exists():
        return Path("/tmp/gantry-local-agent")
    return DATA_DIR / "local-agent-workspaces"


def _is_within(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def _reject_unsafe_raw_path(raw: str) -> Path:
    text = (raw or "").strip()
    if not text or text in {".", "./"}:
        raise RunnerError("A workspace-relative file path is required")
    if "\x00" in text or "\\" in text:
        raise RunnerError(f"Path is not allowed: {raw!r}")
    given = Path(text)
    if given.is_absolute() or text.startswith("/"):
        raise RunnerError(f"Absolute paths are not allowed: {raw!r}")
    if ".." in given.parts:
        raise RunnerError(f"Path escapes the workspace: {raw!r}")
    if ".git" in given.parts:
        raise RunnerError(f"Git metadata paths are not allowed: {raw!r}")
    return given


def _reject_escaping_symlinks(root: Path, given: Path, raw: str) -> None:
    current = root
    for part in given.parts:
        current = current / part
        if not current.is_symlink():
            continue
        try:
            target = current.resolve(strict=True)
        except (FileNotFoundError, OSError) as exc:
            raise RunnerError(f"Dead symlink is not allowed: {raw!r}") from exc
        if not _is_within(root, target):
            raise RunnerError(f"Symlink escapes the workspace: {raw!r}")


def _reject_unsafe_inode(path: Path, raw: str) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RunnerError(f"Path is not accessible: {raw!r}") from exc
    if stat.S_ISLNK(info.st_mode):
        return
    if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
        raise RunnerError(f"Only regular files and directories are allowed: {raw!r}")
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise RunnerError(f"Hard links are not allowed: {raw!r}")


def resolve_workspace_path(
    workspace: Path,
    raw: str,
    *,
    must_exist: bool = False,
    allow_directory: bool = True,
    allow_workspace_root: bool = False,
) -> Path:
    """Resolve ``raw`` inside ``workspace`` or raise :class:`RunnerError`."""
    text = (raw or "").strip()
    root = workspace.resolve()
    if allow_workspace_root and (not text or text in {".", "./"}):
        if must_exist and not root.exists():
            raise RunnerError("Workspace path does not exist")
        return root
    given = _reject_unsafe_raw_path(raw)
    _reject_escaping_symlinks(root, given, raw)
    candidate = root / given
    _reject_unsafe_inode(candidate, raw)
    resolved = candidate.resolve()
    if resolved != root and not _is_within(root, resolved):
        raise RunnerError(f"Path escapes the workspace: {raw!r}")
    if must_exist and not resolved.exists():
        raise RunnerError(f"Path does not exist: {raw!r}")
    if resolved.exists():
        _reject_unsafe_inode(resolved, raw)
    if not allow_directory and resolved.exists() and resolved.is_dir():
        raise RunnerError(f"Path is a directory: {raw!r}")
    return resolved


def open_regular_file(path: Path, flags: int) -> int:
    """Open ``path`` with ``O_NOFOLLOW|O_NONBLOCK`` and require a unique regular file."""
    open_flags = flags | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, open_flags)
    except OSError as exc:
        raise RunnerError(f"Could not open {path.name}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RunnerError("Only unique regular files are allowed")
        return fd
    except Exception:
        os.close(fd)
        raise


def read_regular_bytes(path: Path, max_bytes: int) -> bytes:
    fd = open_regular_file(path, os.O_RDONLY)
    try:
        info = os.fstat(fd)
        if info.st_size > max_bytes:
            raise RunnerError("File is larger than the read cap")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            piece = os.read(fd, min(65536, remaining))
            if not piece:
                break
            chunks.append(piece)
            remaining -= len(piece)
        data = b"".join(chunks)
        if len(data) > max_bytes:
            raise RunnerError("File is larger than the read cap")
        return data
    finally:
        os.close(fd)


def write_regular_text(path: Path, text: str) -> None:
    encoded = text.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise RunnerError(f"Could not write {path.name}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RunnerError("Only unique regular files are allowed")
        os.ftruncate(fd, 0)
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            view = view[written:]
    finally:
        os.close(fd)


def _secret_like_name(name: str) -> bool:
    lowered = name.lower()
    if lowered in _SECRET_FILE_NAMES or lowered.startswith(".env."):
        return True
    return lowered.endswith(_SECRET_FILE_SUFFIXES)


def _safe_regular_file(path: Path, root: Path) -> os.stat_result | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if not _is_within(root, resolved):
        return None
    return info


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
            if _secret_like_name(name):
                continue
            src = current / name
            info = _safe_regular_file(src, source_root)
            if info is None:
                continue
            files += 1
            bytes_copied += info.st_size
            if files > _MAX_COPY_FILES or bytes_copied > _MAX_COPY_BYTES:
                raise RunnerError("Worktree is too large to copy into the local workspace")
            shutil.copy2(src, target_dir / name, follow_symlinks=False)


def prepare_workspace(
    task_id: str,
    worktree_path: str,
    *,
    root: str | Path | None = None,
) -> Path:
    """Create a unique scratch workspace seeded from the read-only worktree."""
    validate_task_id(task_id)
    base = Path(root) if root is not None else local_workspace_root()
    base.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix=f"{task_id}-", dir=base))
    os.chmod(workspace, 0o700)
    try:
        source = Path(worktree_path)
        if source.is_dir():
            _copy_tree(source, workspace)
        return workspace.resolve()
    except Exception:
        shutil.rmtree(workspace, ignore_errors=True)
        raise


def cleanup_workspace(workspace: Path) -> None:
    shutil.rmtree(workspace, ignore_errors=True)


def _snapshot_entry(path: Path, root: Path) -> tuple[str, str | None, int] | None:
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        return None
    if rel == ".git" or rel.startswith(".git/"):
        return None
    try:
        listed = path.lstat()
    except OSError:
        return rel, None, 0
    if not stat.S_ISREG(listed.st_mode) or listed.st_nlink != 1:
        return None
    info = _safe_regular_file(path, root)
    if info is None:
        return rel, None, 0
    if info.st_size > MAX_FILE_BYTES:
        raise RunnerError("Workspace file exceeds the snapshot size cap")
    try:
        data = read_regular_bytes(path, MAX_FILE_BYTES)
        text = data.decode("utf-8")
    except (UnicodeDecodeError, RunnerError, OSError):
        return rel, None, 0
    if "\x00" in text:
        return rel, None, 0
    return rel, text, info.st_size


def snapshot_workspace_entries(workspace: Path) -> tuple[dict[str, str], list[str]]:
    """Return UTF-8 files and separately skipped binary/unreadable paths."""
    root = workspace.resolve()
    files: dict[str, str] = {}
    skipped: list[str] = []
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name for name in dirnames
            if name not in _SKIP_DIR_NAMES and not (current / name).is_symlink()
        ]
        for name in filenames:
            entry = _snapshot_entry(current / name, root)
            if entry is None:
                continue
            rel, text, size = entry
            if text is None:
                skipped.append(rel)
                continue
            if len(files) >= MAX_SNAPSHOT_FILES or total + size > MAX_SNAPSHOT_BYTES:
                raise RunnerError("Workspace snapshot exceeds the size cap")
            files[rel] = text
            total += size
    return files, skipped


def snapshot_workspace(workspace: Path) -> dict[str, str]:
    """Return relative path -> UTF-8 text for regular files in the workspace."""
    files, _skipped = snapshot_workspace_entries(workspace)
    return files
