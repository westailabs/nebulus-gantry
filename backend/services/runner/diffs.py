"""Unified-diff helpers shared by adapters and the apply service."""
from __future__ import annotations

import difflib
import re
from pathlib import PurePosixPath

from backend.services.redact import added_line_secret
from backend.services.runner.errors import InvalidDiffError, RunnerError

_NO_EOL = "\\ No newline at end of file\n"
_PATH_LINE = re.compile(r"^(?:---|\+\+\+) (?P<path>[^\t\n]+)")
_HUNK = re.compile(r"^@@ -\d+(?:,(?P<old>\d+))? \+\d+(?:,(?P<new>\d+))? @@")
_GIT_HEADER = re.compile(r"^diff --git a/(?P<a>\S+) b/(?P<b>\S+)$")
_MODE_TOKEN = re.compile(r"\bmode (?P<mode>120000|160000)\b")
_FORBIDDEN_PREFIXES = (".git/",)


def _with_eol(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if line.endswith("\n"):
            out.append(line)
        else:
            out.append(line + "\n" + _NO_EOL)
    return out


def make_file_diff(path: str, old: str | None, new: str) -> str:
    """Build a git-style unified diff creating (``old`` is None) or modifying ``path``."""
    new_lines = new.splitlines(keepends=True)
    header = f"diff --git a/{path} b/{path}\n"
    if old is None:
        prefix = f"{header}new file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        if not new_lines:
            # git apply --check rejects a 0-line hunk on an empty new file.
            return prefix
        body = "".join(f"+{line}" for line in _with_eol(new_lines))
        return f"{prefix}@@ -0,0 +1,{len(new_lines)} @@\n{body}"
    old_lines = old.splitlines(keepends=True)
    diff_lines = list(difflib.unified_diff(old_lines, new_lines, f"a/{path}", f"b/{path}", n=3))
    out: list[str] = [header]
    for raw in diff_lines:
        if raw.startswith(("---", "+++", "@@")):
            out.append(raw if raw.endswith("\n") else raw + "\n")
        elif raw.endswith("\n"):
            out.append(raw)
        else:
            out.append(raw + "\n" + _NO_EOL)
    return "".join(out)


def make_delete_diff(path: str, old: str) -> str:
    """Build a git-style unified diff deleting ``path``."""
    old_lines = old.splitlines(keepends=True)
    header = f"diff --git a/{path} b/{path}\n"
    prefix = f"{header}deleted file mode 100644\n--- a/{path}\n+++ /dev/null\n"
    if not old_lines:
        # git apply --check rejects a 0-line hunk on an empty file.
        return prefix
    body = "".join(f"-{line}" for line in _with_eol(old_lines))
    return f"{prefix}@@ -1,{len(old_lines)} +0,0 @@\n{body}"


_CI_WORKFLOW_MARKERS = (
    ".github/workflows/",
    ".gitlab-ci.yml",
    ".circleci/",
    "azure-pipelines.yml",
    "azure-pipelines.yaml",
)
_SENSITIVE_NAMES = frozenset({
    "conftest.py",
    "sitecustomize.py",
    "pytest.ini",
    ".envrc",
    "pyproject.toml",
    "setup.py",
    ".pre-commit-config.yaml",
    "makefile",
    "pre-commit",
    "pre-push",
    "commit-msg",
    "prepare-commit-msg",
})


def sensitive_diff_paths(paths: list[str]) -> list[str]:
    """Return paths that need an extra warning in the approval UI."""
    flagged: list[str] = []
    for path in paths:
        lowered = path.replace("\\", "/").lower()
        name = lowered.rsplit("/", 1)[-1]
        if name in _SENSITIVE_NAMES or name.endswith(".pth"):
            flagged.append(path)
            continue
        if any(marker in lowered for marker in _CI_WORKFLOW_MARKERS):
            flagged.append(path)
            continue
        if (
            lowered.startswith("hooks/")
            or "/hooks/" in f"/{lowered}"
            or lowered.startswith(".husky/")
            or "/.husky/" in f"/{lowered}"
        ):
            flagged.append(path)
    return flagged


def _check_path(raw: str) -> str | None:
    path = raw.strip()
    if path == "/dev/null":
        return None
    if path.startswith('"'):
        raise InvalidDiffError(f"Quoted diff paths are not supported: {raw!r}")
    if path.startswith(("a/", "b/")):
        path = path[2:]
    posix = PurePosixPath(path)
    if not path or posix.is_absolute() or "\\" in path or ".." in posix.parts:
        raise InvalidDiffError(f"Diff path escapes the worktree: {raw!r}")
    normalized = posix.as_posix()
    if normalized == ".git" or normalized.startswith(_FORBIDDEN_PREFIXES) or "/.git/" in f"/{normalized}":
        raise InvalidDiffError(f"Diff touches git metadata: {raw!r}")
    return normalized


def diff_paths(diff: str) -> list[str]:  # noqa: C901
    """Return the sorted, validated worktree-relative paths a diff touches.

    Hunk bodies are skipped by line count so content such as ``-- comment`` is
    never mistaken for a file header. Raises :class:`InvalidDiffError` for empty
    diffs, absolute/``..`` paths, ``.git`` paths, or text that is not a unified diff.
    """
    if not diff or not diff.strip():
        raise InvalidDiffError("Diff is empty")
    if "\x00" in diff:
        raise InvalidDiffError("Diff contains NUL bytes")
    paths: set[str] = set()
    saw_hunk = False
    saw_file_mode = False
    saw_old = False
    saw_new = False
    old_left = new_left = 0

    def add(raw: str) -> None:
        checked = _check_path(raw)
        if checked:
            paths.add(checked)

    for line in diff.splitlines():
        if old_left > 0 or new_left > 0:
            if line.startswith(" ") or line == "":
                old_left -= 1
                new_left -= 1
            elif line.startswith("-"):
                old_left -= 1
            elif line.startswith("+"):
                new_left -= 1
            elif not line.startswith("\\"):
                raise InvalidDiffError("Malformed hunk body")
            continue
        mode_match = _MODE_TOKEN.search(line)
        if mode_match:
            mode = mode_match.group("mode")
            raise InvalidDiffError(
                f"Diff uses forbidden file mode {mode} "
                "(symlinks and submodules are not allowed)"
            )
        hunk = _HUNK.match(line)
        if hunk:
            saw_hunk = True
            old_left = int(hunk.group("old") if hunk.group("old") is not None else 1)
            new_left = int(hunk.group("new") if hunk.group("new") is not None else 1)
            continue
        if line.startswith(("new file mode ", "deleted file mode ")):
            saw_file_mode = True
        header = _GIT_HEADER.match(line)
        if header:
            add(header.group("a"))
            add(header.group("b"))
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            add(line.split(" ", 2)[2])
        else:
            match = _PATH_LINE.match(line)
            if match:
                if line.startswith("--- "):
                    saw_old = True
                elif line.startswith("+++ "):
                    saw_new = True
                add(match.group("path"))
    if old_left > 0 or new_left > 0:
        raise InvalidDiffError("Truncated hunk")
    if not saw_old or not saw_new:
        raise InvalidDiffError("Diff is missing ---/+++ file headers")
    if (not saw_hunk and not saw_file_mode) or not paths:
        raise InvalidDiffError("Text is not a unified diff with hunks")
    return sorted(paths)


_PATH_HEADER = re.compile(
    r"^(?:diff --git a/(?P<git_a>\S+) b/(?P<git_b>\S+)"
    r"|(?:---|\+\+\+) (?P<header>[^\t\n]+)"
    r"|(?:rename|copy) (?:from|to) (?P<moved>.+))$"
)


def _header_path(raw: str) -> str | None:
    path = raw.strip()
    if path in {"", "/dev/null"}:
        return None
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return path or None


def _refuse_secret_path(path: str | None, location: str) -> None:
    if path and added_line_secret(path):
        raise RunnerError(f"Diff touches a secret path in a {location} header")


def _scan_path_headers(line: str) -> str | None:
    match = _PATH_HEADER.match(line)
    if not match:
        return None
    if match.group("git_a") is not None:
        _refuse_secret_path(match.group("git_a"), "diff --git")
        _refuse_secret_path(match.group("git_b"), "diff --git")
        return match.group("git_b")
    if match.group("moved") is not None:
        location = "rename" if line.startswith("rename ") else "copy"
        _refuse_secret_path(match.group("moved").strip(), location)
        return None
    path = _header_path(match.group("header") or "")
    location = "---" if line.startswith("--- ") else "+++"
    _refuse_secret_path(path, location)
    return path


def _secret_line_error(path: str, line_no: int) -> RunnerError:
    if path and added_line_secret(path):
        return RunnerError("Diff contains a secret")
    if path:
        return RunnerError(f"Diff contains a secret in {path}:{line_no}")
    return RunnerError("Diff contains a secret")


def _hunk_starts(line: str) -> tuple[int, int, int, int]:
    hunk = _HUNK.match(line)
    if hunk is None:
        raise InvalidDiffError("Malformed hunk header")
    old_left = int(hunk.group("old") if hunk.group("old") is not None else 1)
    new_left = int(hunk.group("new") if hunk.group("new") is not None else 1)
    minus = line.split("-", 1)[1]
    old_start = minus.split(",", 1)[0].split(" ", 1)[0]
    plus = line.split("+", 1)[1]
    new_start = plus.split(",", 1)[0].split(" ", 1)[0]
    try:
        old_line = max(0, int(old_start) - 1)
    except ValueError:
        old_line = 0
    try:
        new_line = max(0, int(new_start) - 1)
    except ValueError:
        new_line = 0
    return old_left, new_left, old_line, new_line


def _scan_hunk_line(
    line: str,
    current: str,
    old_line: int,
    new_line: int,
    old_left: int,
    new_left: int,
) -> tuple[int, int, int, int]:
    if line.startswith("+"):
        new_line += 1
        new_left -= 1
        if added_line_secret(line[1:]):
            raise _secret_line_error(current, new_line)
    elif line.startswith("-"):
        old_line += 1
        old_left -= 1
        if added_line_secret(line[1:]):
            raise _secret_line_error(current, old_line)
    elif line.startswith(" ") or line == "":
        old_left -= 1
        new_left -= 1
        old_line += 1
        new_line += 1
        payload = line[1:] if line.startswith(" ") else line
        if added_line_secret(payload):
            raise _secret_line_error(current, new_line)
    elif not line.startswith("\\"):
        raise InvalidDiffError("Malformed hunk body")
    return old_line, new_line, old_left, new_left


def refuse_added_secrets(diff: str) -> None:
    """Refuse a plan when a touched path or hunk line contains an explicit secret.

    Paths from ``diff --git``, ``---`` / ``+++``, and rename/copy headers are
    scanned, as are ``+``, ``-``, and context lines. Path errors name only the
    header location. Line errors never include the secret text.
    """
    current = ""
    new_line = 0
    old_line = 0
    old_left = new_left = 0
    for line in diff.splitlines():
        if old_left > 0 or new_left > 0:
            old_line, new_line, old_left, new_left = _scan_hunk_line(
                line, current, old_line, new_line, old_left, new_left,
            )
            continue
        if _HUNK.match(line):
            old_left, new_left, old_line, new_line = _hunk_starts(line)
            continue
        found = _scan_path_headers(line)
        if found:
            current = found
