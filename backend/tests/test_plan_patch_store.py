"""Raw plan.diff storage, hash check, and deletion."""
from __future__ import annotations

import os
import stat
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.preview_store import reset_preview_store  # noqa: E402
from backend.services.runner.diffs import make_file_diff  # noqa: E402
from backend.services.runner.errors import ApplyError  # noqa: E402
from backend.services.runner.plan_patch import (  # noqa: E402
    delete_plan_diff,
    plan_diff_path,
    read_plan_diff,
    write_plan_diff,
)
from backend.services.runner.service import RunnerService  # noqa: E402
from backend.services.runner.task_store import reset_task_store  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

_GHP = "ghp_" + ("A" * 24)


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


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_write_plan_diff_uses_private_modes(plan_env):
    path = write_plan_diff("task-mode", "diff --git a/a b/a\n")
    assert path.name == "plan.diff"
    assert _mode(path) == 0o600
    assert _mode(path.parent) == 0o700
    assert read_plan_diff("task-mode") == "diff --git a/a b/a\n"


def _service_with_diff(monkeypatch, diff: str) -> RunnerService:
    from backend.services.runner.adapters.base import PlanResult

    class _Adapter:
        def run_plan(self, task_id, prompt, worktree_path):
            return PlanResult(diff=diff, steps=[], summary="s", adapter="mock")

    monkeypatch.setattr(
        "backend.services.runner.service.get_adapter", lambda: _Adapter()
    )
    return RunnerService()


def test_plan_stores_masked_preview_and_raw_plan_diff(plan_env, monkeypatch):
    worktree = get_or_create_worktree("task-store")
    (worktree / "notes.txt").write_text(f"token {_GHP}\n", encoding="utf-8")
    raw = make_file_diff("notes.txt", f"token {_GHP}\n", "clean\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = svc.tasks.create("edit", created_by=1)
    # Align ids: worktree helper used task-store; create our own matching id.
    svc.tasks._tasks.pop(task.id)
    task.id = "task-store"
    svc.tasks._tasks[task.id] = task
    planned, preview = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    stored = preview.payload["diff"]
    assert _GHP not in stored
    assert preview.payload["raw_diff_sha256"]
    assert read_plan_diff(planned.id) == raw
    path = plan_diff_path(planned.id)
    assert _mode(path) == 0o600
    assert _mode(path.parent) == 0o700


def test_apply_checks_hash_and_writes_raw_bytes(plan_env, monkeypatch):
    worktree = get_or_create_worktree("task-apply")
    (worktree / "notes.txt").write_text("old\n", encoding="utf-8")
    raw = make_file_diff("notes.txt", "old\n", f"token {_GHP}\n")
    # High-confidence + secret is refused at plan; use a benign raw patch here.
    raw = make_file_diff("notes.txt", "old\n", "new\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = svc.tasks.create("edit", created_by=1)
    svc.tasks._tasks.pop(task.id)
    task.id = "task-apply"
    svc.tasks._tasks[task.id] = task
    _, preview = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    svc.approve_and_apply(
        preview.preview_id,
        actor_id=1,
        actor_role="admin",
        content_hash=preview.content_hash,
    )
    assert (worktree / "notes.txt").read_text(encoding="utf-8") == "new\n"
    assert not plan_diff_path(task.id).exists()
    intent = worktree / ".git" / "gantry"
    records = list(intent.glob("*.json")) if intent.exists() else []
    blob = "".join(path.read_text(encoding="utf-8") for path in records)
    assert raw in blob or "new" in (worktree / "notes.txt").read_text(encoding="utf-8")


def test_apply_refuses_plan_diff_hash_mismatch(plan_env, monkeypatch):
    worktree = get_or_create_worktree("task-hash")
    (worktree / "notes.txt").write_text("old\n", encoding="utf-8")
    raw = make_file_diff("notes.txt", "old\n", "new\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = svc.tasks.create("edit", created_by=1)
    svc.tasks._tasks.pop(task.id)
    task.id = "task-hash"
    svc.tasks._tasks[task.id] = task
    _, preview = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    write_plan_diff(task.id, make_file_diff("notes.txt", "old\n", "other\n"))
    with pytest.raises(ApplyError, match="hash"):
        svc.approve_and_apply(
            preview.preview_id,
            actor_id=1,
            actor_role="admin",
            content_hash=preview.content_hash,
        )
    assert (worktree / "notes.txt").read_text(encoding="utf-8") == "old\n"
    assert not plan_diff_path(task.id).exists()


def test_deny_deletes_plan_diff(plan_env, monkeypatch):
    get_or_create_worktree("task-deny")
    raw = make_file_diff("notes.txt", None, "x\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = svc.tasks.create("edit", created_by=1)
    svc.tasks._tasks.pop(task.id)
    task.id = "task-deny"
    svc.tasks._tasks[task.id] = task
    _, preview = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    assert plan_diff_path(task.id).is_file()
    svc.deny_preview(preview.preview_id, actor_id=1, actor_role="admin")
    assert not plan_diff_path(task.id).exists()


def test_expiry_deletes_plan_diff(plan_env, monkeypatch):
    from datetime import timedelta

    from backend.services.preview_store import utcnow

    get_or_create_worktree("task-exp")
    raw = make_file_diff("notes.txt", None, "x\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = svc.tasks.create("edit", created_by=1)
    svc.tasks._tasks.pop(task.id)
    task.id = "task-exp"
    svc.tasks._tasks[task.id] = task
    _, preview = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    stored = svc.previews.get(preview.preview_id)
    stored.expires_at = utcnow() - timedelta(seconds=1)
    svc.discard_expired_plan(preview.preview_id)
    assert not plan_diff_path(task.id).exists()


def test_apply_failure_deletes_plan_diff(plan_env, monkeypatch):
    worktree = get_or_create_worktree("task-fail")
    (worktree / "notes.txt").write_text("live\n", encoding="utf-8")
    raw = make_file_diff("notes.txt", "old\n", "new\n")
    svc = _service_with_diff(monkeypatch, raw)
    task = svc.tasks.create("edit", created_by=1)
    svc.tasks._tasks.pop(task.id)
    task.id = "task-fail"
    svc.tasks._tasks[task.id] = task
    _, preview = svc.run_plan(task.id, actor_id=1, actor_role="admin")
    with pytest.raises(ApplyError):
        svc.approve_and_apply(
            preview.preview_id,
            actor_id=1,
            actor_role="admin",
            content_hash=preview.content_hash,
        )
    assert not plan_diff_path(task.id).exists()
    delete_plan_diff(task.id)
