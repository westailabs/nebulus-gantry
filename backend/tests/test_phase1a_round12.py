"""Round 12: empty-tree intent base is valid only when HEAD does not exist."""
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
from backend.services.runner.diffs import make_file_diff  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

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


def _git(worktree: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.email=g@l", "-c", "user.name=g", *args],
        cwd=worktree,
        text=True,
    )


class TestEmptyTreeBaseRequiresNoHeadR111:
    def test_planted_empty_tree_intent_in_repo_with_commits_is_abandoned(self, db):
        pending = ensure_pending_apply_result(
            db,
            detail={
                "preview_id": "p-empty-base",
                "task_id": "t-empty-base",
                "outcome": "pending",
            },
        )
        worktree = get_or_create_worktree("t-empty-base")
        (worktree / "README").write_text("base\n", encoding="utf-8")
        _git(worktree, "add", "README")
        _git(worktree, "commit", "-m", "seed")
        head = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=worktree,
            capture_output=True,
            text=True,
        )
        assert head.returncode == 0, "fixture must already have a commit"

        diff = make_file_diff("gantry-mock.txt", None, "applied\n")
        (worktree / "gantry-mock.txt").write_text("applied\n", encoding="utf-8")
        intent = worktree / ".git" / "gantry" / "applying-p-empty-base.json"
        intent.parent.mkdir(parents=True, exist_ok=True)
        intent.write_text(
            json.dumps(
                {
                    "preview_id": "p-empty-base",
                    "pending_id": pending.id,
                    "paths": ["gantry-mock.txt"],
                    "base_sha": EMPTY_TREE,
                    "diff": diff,
                    "post_hash": "0" * 64,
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
        ), "an empty-tree intent in a repo with commits must not apply"
        assert any(
            d.get("pending_id") == pending.id and d.get("outcome") == "abandoned"
            for d in outcomes
        )
