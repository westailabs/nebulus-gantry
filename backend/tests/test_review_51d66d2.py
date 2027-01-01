"""Review fixes for 51d66d2: age-based plan sweep, PEM hunks, warning tuning."""
from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.preview_store import (  # noqa: E402
    get_preview_ttl_seconds,
    reset_preview_store,
)
from backend.services.redact import weak_secret_warning  # noqa: E402
from backend.services.runner.apply_service import apply_diff  # noqa: E402
from backend.services.runner.diffs import (  # noqa: E402
    approval_diff_view,
    make_file_diff,
    mask_diff_record,
)
from backend.services.runner.errors import ApplyError  # noqa: E402
from backend.services.runner.plan_patch import (  # noqa: E402
    apply_patch_dir,
    hold_apply_lock,
    plan_diff_path,
    plan_root,
    sweep_age_seconds,
    sweep_plan_root,
    write_plan_diff,
)
from backend.services.runner.task_store import reset_task_store  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

_PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
_B64 = "A" * 40


@pytest.fixture
def plan_env(tmp_path, monkeypatch):
    monkeypatch.setenv("GANTRY_PLAN_ROOT", str(tmp_path / "plans"))
    monkeypatch.setattr(
        "backend.config.settings.worktree_root", str(tmp_path / "worktrees")
    )
    reset_task_store()
    reset_preview_store()
    yield tmp_path
    reset_task_store()
    reset_preview_store()


def _age(path: Path, seconds: float) -> None:
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def _multi_hunk_diff(path: str, hunks: list[tuple[str, str]]) -> str:
    parts = [f"diff --git a/{path} b/{path}\n", f"--- a/{path}\n", f"+++ b/{path}\n"]
    old_line = 1
    new_line = 1
    for old, new in hunks:
        old_lines = old.splitlines()
        new_lines = new.splitlines()
        parts.append(
            f"@@ -{old_line},{len(old_lines)} +{new_line},{len(new_lines)} @@\n"
        )
        parts.extend(f"-{line}\n" for line in old_lines)
        parts.extend(f"+{line}\n" for line in new_lines)
        old_line += len(old_lines) + 3
        new_line += len(new_lines) + 3
    return "".join(parts)


# --- Sweep redesign -----------------------------------------------------------


def test_sweep_age_is_at_least_twice_ttl_or_ttl_plus_ten_minutes():
    ttl = get_preview_ttl_seconds()
    assert sweep_age_seconds() >= max(2 * ttl, ttl + 600)


def test_plan_saved_before_preview_survives_sweep(plan_env):
    write_plan_diff("task-early", "diff --git a/a b/a\n")
    sweep_plan_root()
    assert plan_diff_path("task-early").is_file()


def test_in_flight_apply_survives_sweep(plan_env):
    write_plan_diff("task-lock", "diff --git a/a b/a\n")
    path = plan_diff_path("task-lock")
    _age(path, sweep_age_seconds() + 30)
    _age(path.parent, sweep_age_seconds() + 30)
    with hold_apply_lock("task-lock"):
        sweep_plan_root()
        assert path.is_file()
    sweep_plan_root()
    assert not path.exists()


def test_apply_patch_survives_sweep_mid_apply(plan_env):
    patch_dir = apply_patch_dir()
    patch_dir.mkdir(parents=True, exist_ok=True)
    patch = patch_dir / "apply-mid.patch"
    patch.write_text("diff --git a/a b/a\n", encoding="utf-8")
    _age(patch, sweep_age_seconds() + 30)
    sweep_plan_root()
    assert patch.is_file()


def test_symlinked_task_dir_is_skipped(plan_env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "plan.diff"
    secret.write_text("keep-me\n", encoding="utf-8")
    root = plan_root()
    root.mkdir(parents=True, exist_ok=True)
    link = root / "task-link"
    link.symlink_to(outside)
    _age(outside, sweep_age_seconds() + 30)
    sweep_plan_root()
    assert secret.read_text(encoding="utf-8") == "keep-me\n"
    assert link.is_symlink()


def test_expired_unlocked_plan_is_removed(plan_env):
    write_plan_diff("task-old", "diff --git a/a b/a\n")
    path = plan_diff_path("task-old")
    _age(path, sweep_age_seconds() + 30)
    _age(path.parent, sweep_age_seconds() + 30)
    sweep_plan_root()
    assert not path.exists()


def test_failed_apply_rolls_back_worktree(plan_env, monkeypatch):
    worktree = get_or_create_worktree("task-roll")
    (worktree / "notes.txt").write_text("old\n", encoding="utf-8")
    diff = make_file_diff("notes.txt", "old\n", "new\n")

    real_apply = __import__(
        "backend.services.runner.apply_service", fromlist=["_git_apply"]
    )._git_apply

    def flaky(worktree_path, patch_file, *extra):
        result = real_apply(worktree_path, patch_file, *extra)
        if extra:
            return result
        (worktree / "notes.txt").write_text("half\n", encoding="utf-8")
        result.returncode = 1
        return result

    monkeypatch.setattr(
        "backend.services.runner.apply_service._git_apply", flaky
    )
    with pytest.raises(ApplyError):
        apply_diff("p-roll", diff, str(worktree))
    assert (worktree / "notes.txt").read_text(encoding="utf-8") == "old\n"


# --- PEM masking --------------------------------------------------------------


def test_pem_begin_in_earlier_hunk_masks_later_body():
    diff = _multi_hunk_diff(
        "key.pem",
        [
            ("-----BEGIN PRIVATE KEY-----\nkeep-a\n", "gone-a\nkeep-a\n"),
            (f"{_PEM_BODY}\n-----END PRIVATE KEY-----\n", "gone-b\n"),
        ],
    )
    view = approval_diff_view(diff)
    stored = mask_diff_record(diff)
    assert _PEM_BODY not in view
    assert _PEM_BODY not in stored


def test_hunk_starting_inside_key_body_is_masked():
    diff = _multi_hunk_diff(
        "key.pem",
        [
            (f"{_PEM_BODY}\n{_PEM_BODY}\n{_PEM_BODY}\n", "gone\n"),
        ],
    )
    view = approval_diff_view(diff)
    stored = mask_diff_record(diff)
    assert _PEM_BODY not in view
    assert _PEM_BODY not in stored
    assert _B64 not in approval_diff_view(
        _multi_hunk_diff("blob.txt", [(f"{_B64}\n{_B64}\n{_B64}\n", "x\n")])
    )


def test_approval_plus_lines_stay_raw_inside_pem():
    diff = make_file_diff(
        "key.pem",
        "-----BEGIN PRIVATE KEY-----\nold\n-----END PRIVATE KEY-----\n",
        "-----BEGIN PRIVATE KEY-----\nnewsecretbodyvalue\n-----END PRIVATE KEY-----\n",
    )
    view = approval_diff_view(diff)
    assert "newsecretbodyvalue" in view
    assert "-----BEGIN PRIVATE KEY-----" not in view


# --- Warning tuning -----------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "if password == stored:",
        "token = None",
        "password =",
        "API_KEY=$API_KEY",
        "token = request.headers.get('X')",
        "secret: see docs",
        "token = a.b",
        "password = os.environ['X']",
        "password = os.getenv('X')",
    ],
)
def test_comparisons_and_variable_assignments_do_not_warn(line):
    assert weak_secret_warning(line) is False


@pytest.mark.parametrize(
    "line",
    [
        "password = huntersecret",
        "password: correcthorsebattery",
        "api_key: changeme",
        "password=lowercaseweak",
        "password: hunter2secret # comment",
        "api_key: hunter2secret # comment",
        "password: correct.horse.battery",
        "secret: x(y)",
        "password = environment123",
    ],
)
def test_letters_only_unquoted_secrets_warn(line):
    assert weak_secret_warning(line) is True


def test_unquoted_yaml_password_warns():
    assert weak_secret_warning("password: hunter2secret") is True
    assert weak_secret_warning("secret: see docs") is False
