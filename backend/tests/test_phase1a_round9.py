"""Round 9: forged apply markers, apply/marker crash window, Colima skip audit."""
from __future__ import annotations

import json
import os
import sqlite3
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
from backend.services.runner.apply_service import apply_diff  # noqa: E402
from backend.services.runner.diffs import make_file_diff  # noqa: E402
from backend.services.runner.errors import ApplyError  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


FAKE_DOCKER = r'''#!/bin/sh
# Minimal docker stub for gantry-start tests.
cmd="$1"
shift
if [ "$cmd" = "volume" ]; then
  sub="$1"
  shift
  if [ "$sub" = "create" ]; then
    mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
    echo "$GANTRY_DATA_VOLUME"
    exit 0
  fi
  if [ "$sub" = "inspect" ]; then
    if [ "${GANTRY_FAKE_VOLUME_FAIL:-}" = "1" ]; then
      echo "volume missing" >&2
      exit 1
    fi
    mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
    echo "$GANTRY_FAKE_VOLUME_MOUNT"
    exit 0
  fi
fi
if [ "$cmd" = "run" ]; then
  if [ "${GANTRY_FAKE_VOLUME_FAIL:-}" = "1" ]; then
    echo "volume missing" >&2
    exit 1
  fi
  mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
  # Execute the container command locally against the fake volume mount.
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
  # Drop image name.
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
    fake_docker = tmp_path / "docker"
    fake_docker.write_text(FAKE_DOCKER)
    fake_docker.chmod(0o755)
    volume = tmp_path / "gantry-data-volume"
    volume.mkdir()
    env["PATH"] = f"{tmp_path}{os.pathsep}" + env.get("PATH", "")
    env["GANTRY_DATA_VOLUME"] = "gantry-data"
    env["GANTRY_FAKE_VOLUME_MOUNT"] = str(volume)
    log_path = tmp_path / "gantry-start.log"
    env["GANTRY_START_LOG"] = str(log_path)
    env.update(extra)
    return env, volume, log_path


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


def _seed_base_commit(worktree: Path) -> str:
    (worktree / "README").write_text("base\n", encoding="utf-8")
    _git(worktree, "add", "README")
    _git(worktree, "commit", "-m", "seed")
    return _git(worktree, "rev-parse", "HEAD").strip()


class TestForgedMarkerR81:
    def test_base_commit_sha_with_nothing_applied_is_not_applied(self, db):
        pending = ensure_pending_apply_result(
            db,
            detail={"preview_id": "p-forge", "task_id": "t-forge", "outcome": "pending"},
        )
        worktree = get_or_create_worktree("t-forge")
        base = _seed_base_commit(worktree)
        marker = worktree / ".git" / "gantry" / "applied-p-forge.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps(
                {
                    "preview_id": "p-forge",
                    "pending_id": pending.id,
                    "commit_sha": base,
                    "post_hash": "0" * 64,
                    "paths": ["README"],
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
        ), "a planted base-commit marker must not reconcile as applied"
        assert any(
            d.get("pending_id") == pending.id and d.get("outcome") == "abandoned"
            for d in outcomes
        )


class TestApplyMarkerCrashR82:
    def test_crash_after_git_apply_before_marker_is_applied_incomplete(
        self, db, monkeypatch
    ):
        pending = ensure_pending_apply_result(
            db,
            detail={"preview_id": "p-crash", "task_id": "t-crash", "outcome": "pending"},
        )
        worktree = get_or_create_worktree("t-crash")
        _seed_base_commit(worktree)
        diff = make_file_diff("gantry-mock.txt", None, "applied\n")

        real_write = Path.write_text

        def crash_on_marker(self, *args, **kwargs):
            if self.name == "applied-p-crash.json":
                raise RuntimeError("crash before marker write")
            return real_write(self, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", crash_on_marker)
        with pytest.raises(RuntimeError, match="crash before marker write"):
            apply_diff("p-crash", diff, str(worktree), pending_id=pending.id)

        assert (worktree / "gantry-mock.txt").read_text(encoding="utf-8") == "applied\n"
        marker = worktree / ".git" / "gantry" / "applied-p-crash.json"
        assert not marker.is_file()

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
        assert applied
        assert applied[-1].get("audit_incomplete") is True

    def test_commit_failure_after_apply_rolls_back_worktree(self, db, monkeypatch):
        worktree = get_or_create_worktree("t-rollback")
        _seed_base_commit(worktree)
        diff = make_file_diff("gantry-mock.txt", None, "applied\n")

        def boom(*args, **kwargs):
            raise ApplyError("simulated commit failure")

        monkeypatch.setattr(
            "backend.services.runner.apply_service._commit_apply", boom
        )
        with pytest.raises(ApplyError, match="simulated commit failure"):
            apply_diff("p-rollback", diff, str(worktree), pending_id=1)

        assert not (worktree / "gantry-mock.txt").exists()
        status = _git(worktree, "status", "--porcelain")
        assert status.strip() == ""


class TestSkipAuditDockerRunR83:
    def test_skip_audit_uses_docker_run_against_volume(self, tmp_path):
        env, volume, _ = _start_env(tmp_path, GANTRY_SKIP_FW_GATE="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        source = (REPO_ROOT / "scripts" / "gantry_start.py").read_text(encoding="utf-8")
        assert '"run"' in source or "'run'" in source
        volume_db = volume / "gantry.db"
        assert volume_db.is_file(), "skip audit must land in the gantry-data volume DB"
        conn = sqlite3.connect(str(volume_db))
        rows = conn.execute("SELECT action FROM audit_events").fetchall()
        conn.close()
        assert any("fw_gate" in (action or "") or "skip" in (action or "") for (action,) in rows)

    def test_skip_audit_docker_run_failure_refuses_start(self, tmp_path):
        env, _, _ = _start_env(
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

    def test_docs_note_skip_audit_unverified_on_real_colima(self):
        local = (REPO_ROOT / "docs" / "local-testing.md").read_text(encoding="utf-8")
        insights = (REPO_ROOT / "docs" / "AI_INSIGHTS.md").read_text(encoding="utf-8")
        blob = (local + "\n" + insights).lower()
        assert "unverified" in blob
        assert "colima" in blob
