"""Review fixes for eee0863: Plumb G1-G5 and Lookout S11-S14, F2, N13-N16."""
from __future__ import annotations

import os
import stat
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.preview_store import reset_preview_store  # noqa: E402
from backend.services.redact import (  # noqa: E402
    high_confidence_secret,
    weak_secret_warning,
)
from backend.services.runner.diffs import (  # noqa: E402
    approval_diff_view,
    diff_secret_warnings,
    make_file_diff,
    refuse_added_secrets,
    removed_secret_notices,
)
from backend.services.runner.errors import RunnerError  # noqa: E402
from backend.services.runner.plan_patch import (  # noqa: E402
    plan_diff_path,
    plan_root,
    raw_diff_sha256,
    read_plan_diff,
    write_plan_diff,
)
from backend.services.runner.service import RunnerService  # noqa: E402
from backend.services.runner.task_store import reset_task_store  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

_GHP = "ghp_" + ("A" * 24)
_PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"


def _added(path: str, line: str) -> str:
    return make_file_diff(path, None, line if line.endswith("\n") else line + "\n")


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


def _service_with_diff(monkeypatch, diff: str) -> RunnerService:
    from backend.services.runner.adapters.base import PlanResult

    class _Adapter:
        def run_plan(self, task_id, prompt, worktree_path):
            return PlanResult(diff=diff, steps=[], summary="s", adapter="mock")

    monkeypatch.setattr(
        "backend.services.runner.service.get_adapter", lambda: _Adapter()
    )
    return RunnerService()


def _align_task(svc: RunnerService, task_id: str):
    task = svc.tasks.create("edit", created_by=1)
    svc.tasks._tasks.pop(task.id)
    task.id = task_id
    svc.tasks._tasks[task.id] = task
    return task


# --- G1 / N16 -----------------------------------------------------------------


def test_production_code_does_not_read_rw_prefix_env():
    root = Path(__file__).resolve().parents[1] / "services" / "runner"
    for name in ("sandbox.py", "sandbox_child.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "GANTRY_SANDBOX_TEST_RW_PREFIX" not in text


def test_rw_prefix_env_does_not_make_interpreter_writable(monkeypatch):
    monkeypatch.setenv("GANTRY_SANDBOX_TEST_RW_PREFIX", "1")
    from backend.services.runner import sandbox_child

    assert not hasattr(sandbox_child, "_force_rw_prefix") or (
        sandbox_child._force_rw_prefix() is False  # type: ignore[attr-defined]
    )


# --- G3 / S12 -----------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "password = hunter2secret",
        "postgres://gantry:hunter2secret@db/app",
        "Authorization: Bearer abcdefghijklmnop",
        '"password": "hunter2secret"',
    ],
)
def test_weaker_secret_shapes_warn_and_do_not_refuse(line):
    assert high_confidence_secret(line) is False
    assert weak_secret_warning(line) is True
    diff = _added("app.py", line)
    refuse_added_secrets(diff)
    warnings = diff_secret_warnings(diff)
    assert warnings
    assert all("hunter2secret" not in item for item in warnings)
    assert all("abcdefghijklmnop" not in item for item in warnings)


@pytest.mark.parametrize(
    "line",
    [
        "token = request.headers.get('X')",
        "API_KEY=$API_KEY",
        "secret: see docs",
    ],
)
def test_benign_secret_words_still_do_not_warn(line):
    refuse_added_secrets(_added("app.py", line))
    assert diff_secret_warnings(_added("app.py", line)) == []
    assert weak_secret_warning(line) is False


def test_warned_values_masked_on_minus_and_context_plus_stays_raw():
    old = "password = hunter2secret"
    new = "password = othersecret99"
    diff = make_file_diff(
        "app.py",
        f"keep\n{old}\n",
        f"keep\n{new}\n",
    )
    view = approval_diff_view(diff)
    assert new in view
    assert old not in view
    assert "hunter2secret" not in view


# --- S11 ----------------------------------------------------------------------


def test_approval_view_masks_multiline_pem_on_minus_lines():
    pem = (
        "-----BEGIN PRIVATE KEY-----\n"
        f"{_PEM_BODY}\n"
        "-----END PRIVATE KEY-----\n"
    )
    diff = make_file_diff("key.pem", pem, "removed\n")
    view = approval_diff_view(diff)
    assert _PEM_BODY not in view
    assert "-----BEGIN PRIVATE KEY-----" not in view or "[PRIVATE_KEY" in view
    notices = removed_secret_notices(diff)
    joined = "\n".join(notices)
    assert _PEM_BODY not in joined


def test_approval_view_masks_multiline_pem_on_context_lines():
    pem = (
        "-----BEGIN PRIVATE KEY-----\n"
        f"{_PEM_BODY}\n"
        "-----END PRIVATE KEY-----\n"
        "keep\n"
    )
    diff = make_file_diff("key.pem", pem, pem.replace("keep\n", "changed\n"))
    view = approval_diff_view(diff)
    assert _PEM_BODY not in view


# --- G5 -----------------------------------------------------------------------


def test_warning_helpers_are_safe_on_secret_path():
    secret_path = f"{_GHP}.txt"
    diff = _added(secret_path, "ok\n")
    warnings = diff_secret_warnings(diff)
    notices = removed_secret_notices(diff)
    blob = "\n".join(warnings + notices)
    assert _GHP not in blob
    assert secret_path not in blob


# --- G4 / F2 ------------------------------------------------------------------


def test_write_plan_diff_does_not_follow_planted_symlink(plan_env, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("do-not-touch\n", encoding="utf-8")
    task_dir = plan_root() / "task-link"
    task_dir.mkdir(parents=True)
    planted = task_dir / "plan.diff"
    planted.symlink_to(victim)
    write_plan_diff("task-link", "diff --git a/a b/a\n")
    assert victim.read_text(encoding="utf-8") == "do-not-touch\n"
    path = plan_diff_path("task-link")
    assert path.is_file()
    assert not path.is_symlink()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_plan_diff("task-link") == "diff --git a/a b/a\n"


def test_plan_diff_preserves_crlf_and_hash(plan_env):
    raw = "diff --git a/a b/a\r\n--- a/a\r\n+++ b/a\r\n@@ -1 +1 @@\r\n-old\r\n+new\r\n"
    write_plan_diff("task-crlf", raw)
    loaded = read_plan_diff("task-crlf")
    assert loaded == raw
    assert "\r\n" in loaded
    assert raw_diff_sha256(loaded) == raw_diff_sha256(raw)
    on_disk = plan_diff_path("task-crlf").read_bytes()
    assert on_disk == raw.encode("utf-8")


# --- G2 / S14 -----------------------------------------------------------------


def test_sweep_removes_expired_plan_and_orphan_temp_patch(plan_env, monkeypatch):
    import time

    from backend.services.runner.plan_patch import (
        apply_patch_dir,
        sweep_age_seconds,
        sweep_plan_root,
    )

    get_or_create_worktree("task-sweep")
    raw = make_file_diff("notes.txt", None, "x\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = _align_task(svc, "task-sweep")
    svc.run_plan(task.id, actor_id=1, actor_role="admin")
    plan = plan_diff_path(task.id)
    stamp = time.time() - (sweep_age_seconds() + 30)
    os.utime(plan, (stamp, stamp), follow_symlinks=False)
    os.utime(plan.parent, (stamp, stamp), follow_symlinks=False)
    patch_dir = apply_patch_dir()
    patch_dir.mkdir(parents=True, exist_ok=True)
    orphan = patch_dir / "orphan-apply.patch"
    orphan.write_text(raw, encoding="utf-8")
    leftover = plan.parent / ".plan.deadbeef.tmp"
    leftover.write_text(raw, encoding="utf-8")
    sweep_plan_root(svc)
    assert not plan.exists()
    assert orphan.exists()
    assert not leftover.exists()


def test_sweep_is_wired_into_api_startup():
    text = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(
        encoding="utf-8"
    )
    assert "start_plan_sweep" in text
    assert "stop_plan_sweep" in text


# --- N13 ----------------------------------------------------------------------


def test_old_preview_after_replan_is_superseded_or_shows_own_patch(
    plan_env, monkeypatch
):
    from backend.routers.tasks import _preview_view

    worktree = get_or_create_worktree("task-replan")
    (worktree / "notes.txt").write_text("old\n", encoding="utf-8")
    first = make_file_diff("notes.txt", "old\n", "first-plan\n")
    second = make_file_diff("notes.txt", "old\n", "second-plan\n")
    svc = _service_with_diff(monkeypatch, first)
    task = _align_task(svc, "task-replan")
    _, preview1 = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    monkeypatch.setattr(
        "backend.services.runner.service.get_adapter",
        lambda: type(
            "A",
            (),
            {
                "run_plan": staticmethod(
                    lambda task_id, prompt, worktree_path: __import__(
                        "backend.services.runner.adapters.base",
                        fromlist=["PlanResult"],
                    ).PlanResult(
                        diff=second, steps=[], summary="s2", adapter="mock"
                    )
                )
            },
        )(),
    )
    svc.run_plan(task.id, actor_id=1, actor_role="admin")
    view = _preview_view(svc.get_preview(preview1.preview_id))
    shown = str(view.get("diff") or view.get("payload", {}).get("diff") or "")
    superseded = bool(
        view.get("superseded") or view.get("payload", {}).get("superseded")
    )
    assert superseded or ("first-plan" in shown and "second-plan" not in shown)
    assert "second-plan" not in shown or superseded


# --- N15 ----------------------------------------------------------------------


def test_http_and_audit_errors_are_sanitized():
    from backend.routers.tasks import _preview_http_error, _safe_error_text

    secret = f"boom {_GHP}"
    assert _GHP not in _safe_error_text(RuntimeError(secret))
    http = _preview_http_error(RunnerError(secret))
    assert _GHP not in str(http.detail)


# --- .env.example -------------------------------------------------------------


def test_env_example_documents_plan_root():
    text = Path(__file__).resolve().parents[2].joinpath(".env.example").read_text(
        encoding="utf-8"
    )
    assert "GANTRY_PLAN_ROOT" in text
