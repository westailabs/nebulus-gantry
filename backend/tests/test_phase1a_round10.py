"""Round 10: intent recompute, pinned skip-audit image, volume name checks."""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
from backend.services.runner.apply_service import _tree_hash  # noqa: E402
from backend.services.runner.diffs import make_file_diff  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


FAKE_DOCKER = r'''#!/bin/sh
cmd="$1"
shift
if [ "$cmd" = "volume" ]; then
  mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
  exit 0
fi
if [ "$cmd" = "run" ]; then
  if [ "${GANTRY_FAKE_VOLUME_FAIL:-}" = "1" ]; then
    echo "volume missing" >&2
    exit 1
  fi
  mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --rm|--network|--pull|--user|-u|-v|--volume|-e|--env|-w|--workdir)
        if [ "$1" = "--rm" ]; then shift; continue; fi
        shift
        shift
        ;;
      --network=*|--pull=*|--user=*|--volume=*|-v=*|-e=*|-w=*)
        shift
        ;;
      -*)
        shift
        ;;
      *)
        break
        ;;
    esac
  done
  if [ "$#" -gt 0 ]; then shift; fi
  for arg in "$@"; do
    case "$arg" in
      /app/data/*) arg="$GANTRY_FAKE_VOLUME_MOUNT/${arg#/app/data/}" ;;
      /data/*) arg="$GANTRY_FAKE_VOLUME_MOUNT/${arg#/data/}" ;;
    esac
    set -- "$@" "$arg"
    shift
  done
  exec "$@"
fi
exit 0
'''


def _start_env(tmp_path, **extra):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["GANTRY_RUNNER_TOKEN"] = "r" * 32
    env["GANTRY_APPLY_TOKEN"] = "a" * 32
    env.pop("GANTRY_INTERNAL_TOKEN", None)
    env.pop("GANTRY_SKIP_FW_GATE", None)
    env.pop("GANTRY_SKIP_AUDIT_IMAGE", None)
    fake_docker = tmp_path / "docker"
    fake_docker.write_text(FAKE_DOCKER)
    fake_docker.chmod(0o755)
    volume = tmp_path / "gantry-data-volume"
    volume.mkdir()
    env["PATH"] = f"{tmp_path}{os.pathsep}" + env.get("PATH", "")
    env["GANTRY_DATA_VOLUME"] = "gantry-data"
    env["GANTRY_FAKE_VOLUME_MOUNT"] = str(volume)
    env["GANTRY_START_LOG"] = str(tmp_path / "gantry-start.log")
    env.update(extra)
    return env, volume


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


class TestIntentRecomputeR91:
    def test_planted_intent_matching_current_tree_is_not_applied(self, db):
        pending = ensure_pending_apply_result(
            db,
            detail={"preview_id": "p-intent", "task_id": "t-intent", "outcome": "pending"},
        )
        worktree = get_or_create_worktree("t-intent")
        (worktree / "README").write_text("base\n", encoding="utf-8")
        _git(worktree, "add", "README")
        _git(worktree, "commit", "-m", "seed")
        base_sha = _git(worktree, "rev-parse", "HEAD").strip()
        paths = ["README"]
        diff = make_file_diff("README", "base\n", "applied\n")
        intent = worktree / ".git" / "gantry" / "applying-p-intent.json"
        intent.parent.mkdir(parents=True, exist_ok=True)
        intent.write_text(
            json.dumps(
                {
                    "preview_id": "p-intent",
                    "pending_id": pending.id,
                    "paths": paths,
                    "base_sha": base_sha,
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
        ), "a planted intent whose post_hash matches the untouched tree must not apply"
        assert any(
            d.get("pending_id") == pending.id
            and d.get("outcome") in ("abandoned", "applied")
            for d in outcomes
        )
        clean = [
            d
            for d in outcomes
            if d.get("pending_id") == pending.id
            and d.get("outcome") == "applied"
            and not d.get("audit_incomplete")
        ]
        assert clean == []

    def test_applied_worktree_with_intent_recomputes_as_applied(self, db):
        pending = ensure_pending_apply_result(
            db,
            detail={"preview_id": "p-recompute", "task_id": "t-recompute", "outcome": "pending"},
        )
        worktree = get_or_create_worktree("t-recompute")
        (worktree / "README").write_text("base\n", encoding="utf-8")
        _git(worktree, "add", "README")
        _git(worktree, "commit", "-m", "seed")
        base_sha = _git(worktree, "rev-parse", "HEAD").strip()
        diff = make_file_diff("README", "base\n", "applied\n")
        (worktree / "README").write_text("applied\n", encoding="utf-8")
        paths = ["README"]
        intent = worktree / ".git" / "gantry" / "applying-p-recompute.json"
        intent.parent.mkdir(parents=True, exist_ok=True)
        intent.write_text(
            json.dumps(
                {
                    "preview_id": "p-recompute",
                    "pending_id": pending.id,
                    "paths": paths,
                    "base_sha": base_sha,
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
        applied = [
            d
            for d in outcomes
            if d.get("pending_id") == pending.id and d.get("outcome") == "applied"
        ]
        assert applied, "recomputed apply tree matching the worktree must reconcile as applied"
        assert applied[-1].get("audit_incomplete") is True


class TestSkipAuditImageR96:
    def test_skip_audit_uses_local_backend_image_without_pull(self):
        source = (REPO_ROOT / "scripts" / "gantry_start.py").read_text(encoding="utf-8")
        assert "python:3.12-slim" not in source
        assert "GANTRY_SKIP_AUDIT_IMAGE" not in source
        assert "nebulus-gantry-backend:local" in source
        assert "--network" in source and "none" in source

    def test_skip_audit_still_fail_closed(self, tmp_path):
        env, _ = _start_env(
            tmp_path,
            GANTRY_SKIP_FW_GATE="1",
            GANTRY_FAKE_VOLUME_FAIL="1",
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "fail closed" in (proc.stderr + proc.stdout).lower() or "refusing" in proc.stderr.lower()


class TestVolumeAndImageNames:
    def test_volume_name_rejects_slash_and_paths(self, tmp_path):
        env, _ = _start_env(
            tmp_path,
            GANTRY_SKIP_FW_GATE="1",
            GANTRY_DATA_VOLUME="../escape/gantry-data",
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        combined = (proc.stderr + proc.stdout).lower()
        assert "volume" in combined
        assert "fail closed" in combined or "refusing" in combined or "invalid" in combined

    def test_image_name_cannot_start_with_dash(self):
        from scripts.gantry_start import _skip_audit_image

        image = _skip_audit_image()
        assert image
        assert not image.startswith("-")
        source = (REPO_ROOT / "scripts" / "gantry_start.py").read_text(encoding="utf-8")
        assert "startswith(\"-\")" in source or "startswith('-')" in source
