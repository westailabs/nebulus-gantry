"""Round 11: empty-repo apply recompute, volume fullmatch, skip-audit uid."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.config import settings  # noqa: E402
from backend.database import Base  # noqa: E402
from backend.models.audit_event import AuditEvent  # noqa: E402
from backend.services.audit_service import (  # noqa: E402
    abandon_stale_pending_apply_results,
    ensure_pending_apply_result,
)
from backend.services.runner.apply_service import apply_diff, _tree_hash  # noqa: E402
from backend.services.runner.diffs import make_file_diff  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    maker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(settings, "worktree_root", str(tmp_path / "worktrees"))
    session = maker()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _details(db):
    rows = db.query(AuditEvent).filter_by(action="runner.apply_result").all()
    return [json.loads(r.detail) if r.detail else {} for r in rows]


class TestEmptyRepoApplyR101:
    def test_crash_after_apply_in_empty_repo_is_applied_incomplete(
        self, db, monkeypatch
    ):
        pending = ensure_pending_apply_result(
            db,
            detail={"preview_id": "p-empty", "task_id": "t-empty", "outcome": "pending"},
        )
        worktree = get_or_create_worktree("t-empty")
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=worktree,
            capture_output=True,
            text=True,
        )
        assert head.returncode != 0, "fixture must start with no commits"
        diff = make_file_diff("gantry-mock.txt", None, "applied\n")

        def crash_before_commit(*args, **kwargs):
            raise BaseException("crash after apply before commit")

        monkeypatch.setattr(
            "backend.services.runner.apply_service._commit_apply", crash_before_commit
        )
        with pytest.raises(BaseException, match="crash after apply before commit"):
            apply_diff("p-empty", diff, str(worktree), pending_id=pending.id)

        assert (worktree / "gantry-mock.txt").read_text(encoding="utf-8") == "applied\n"
        marker = worktree / ".git" / "gantry" / "applied-p-empty.json"
        assert not marker.is_file()
        intent = worktree / ".git" / "gantry" / "applying-p-empty.json"
        assert intent.is_file()
        recorded = json.loads(intent.read_text(encoding="utf-8"))
        assert recorded.get("base_sha") == EMPTY_TREE

        abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = _details(db)
        assert not any(
            d.get("pending_id") == pending.id and d.get("outcome") == "abandoned"
            for d in outcomes
        )
        applied = [
            d
            for d in outcomes
            if d.get("pending_id") == pending.id and d.get("outcome") == "applied"
        ]
        assert applied, "crash after apply in an empty repo must reconcile as applied"
        assert applied[-1].get("audit_incomplete") is True

    def test_planted_intent_in_empty_repo_is_abandoned(self, db):
        pending = ensure_pending_apply_result(
            db,
            detail={
                "preview_id": "p-empty-plant",
                "task_id": "t-empty-plant",
                "outcome": "pending",
            },
        )
        worktree = get_or_create_worktree("t-empty-plant")
        paths = ["gantry-mock.txt"]
        diff = make_file_diff("gantry-mock.txt", None, "applied\n")
        intent = worktree / ".git" / "gantry" / "applying-p-empty-plant.json"
        intent.parent.mkdir(parents=True, exist_ok=True)
        intent.write_text(
            json.dumps(
                {
                    "preview_id": "p-empty-plant",
                    "pending_id": pending.id,
                    "paths": paths,
                    "base_sha": EMPTY_TREE,
                    "diff": diff,
                    "post_hash": _tree_hash(worktree, paths),
                    "diff_sha256": "1" * 64,
                    "applied_at": "2026-01-01T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = _details(db)
        assert not any(
            d.get("pending_id") == pending.id and d.get("outcome") == "applied"
            for d in outcomes
        ), "a planted intent in an untouched empty repo must not apply"
        assert any(
            d.get("pending_id") == pending.id and d.get("outcome") == "abandoned"
            for d in outcomes
        )


class TestVolumeFullmatchR101:
    def test_volume_name_rejects_trailing_newline(self):
        from scripts.gantry_start import _validate_volume_name

        with pytest.raises(RuntimeError, match="invalid GANTRY_DATA_VOLUME"):
            _validate_volume_name("gantry-data\n")
        source = (REPO_ROOT / "scripts" / "gantry_start.py").read_text(encoding="utf-8")
        assert "fullmatch" in source


class TestSkipAuditApiUserR102:
    def test_skip_audit_runs_as_api_user_and_requires_db_ownership(self):
        from scripts.gantry_start import _skip_audit_user

        source = (REPO_ROOT / "scripts" / "gantry_start.py").read_text(encoding="utf-8")
        dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
        assert "USER 10001:10001" in dockerfile
        assert _skip_audit_user() == "10001:10001"
        assert '"--user"' in source or "'--user'" in source
        assert "_skip_audit_user()" in source
        assert '"0:0"' not in source.split("def _write_isolation_skip_audit")[1]
        assert "st_uid" in source
        assert "10001:10001" in source
