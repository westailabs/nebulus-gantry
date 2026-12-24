"""Round 8: skip audit volume, marker proof, N4 labels, compose overlays."""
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
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --rm) shift ;;
      --network|--pull|--user|-u|-v|--volume|-e|--env|-w|--workdir) shift; shift ;;
      --network=*|--pull=*|--user=*|--volume=*|-v=*|-e=*|-w=*) shift ;;
      -*) shift ;;
      *) break ;;
    esac
  done
  if [ "$#" -gt 0 ]; then shift; fi
  rewritten=""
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


class TestSkipAuditVolumeR71:
    def test_skip_writes_start_log_and_volume_audit_not_host_db(self, tmp_path):
        env, volume, log_path = _start_env(tmp_path, GANTRY_SKIP_FW_GATE="1")
        host_db = REPO_ROOT / "data" / "gantry.db"
        host_before = host_db.read_bytes() if host_db.exists() else None
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        log_text = log_path.read_text(encoding="utf-8")
        assert "GANTRY_SKIP_FW_GATE" in log_text
        assert "WARNING" in log_text or "skip" in log_text.lower()
        volume_db = volume / "gantry.db"
        assert volume_db.is_file(), "skip audit must land in the gantry-data volume DB"
        conn = sqlite3.connect(str(volume_db))
        rows = conn.execute("SELECT action FROM audit_events").fetchall()
        conn.close()
        assert any("fw_gate" in (action or "") or "skip" in (action or "") for (action,) in rows)
        if host_before is None:
            assert not host_db.exists() or host_db.read_bytes() == b""
        else:
            assert host_db.read_bytes() == host_before

    def test_skip_audit_write_failure_refuses_start(self, tmp_path):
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


class TestMarkerProofR72:
    def _pending(self, db, preview_id, task_id):
        return ensure_pending_apply_result(
            db,
            detail={"preview_id": preview_id, "task_id": task_id, "outcome": "pending"},
        )

    def _write_marker(self, task_id, preview_id, payload: str | dict):
        worktree = get_or_create_worktree(task_id)
        marker = worktree / ".git" / "gantry" / f"applied-{preview_id}.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, dict):
            marker.write_text(json.dumps(payload), encoding="utf-8")
        else:
            marker.write_text(payload, encoding="utf-8")
        return worktree

    def test_empty_marker_is_not_clean_applied(self, db):
        pending = self._pending(db, "p-empty", "t-empty")
        self._write_marker("t-empty", "p-empty", "")
        abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = _details(db)
        applied = [d for d in outcomes if d.get("pending_id") == pending.id and d.get("outcome") == "applied"]
        assert not applied or all(d.get("audit_incomplete") is True for d in applied)
        assert any(
            d.get("pending_id") == pending.id and d.get("outcome") in ("abandoned", "applied")
            for d in outcomes
        )
        clean = [
            d for d in outcomes
            if d.get("pending_id") == pending.id
            and d.get("outcome") == "applied"
            and not d.get("audit_incomplete")
        ]
        assert clean == []
        # Empty marker must not be treated as a successful apply.
        assert not any(
            d.get("pending_id") == pending.id and d.get("outcome") == "applied" for d in outcomes
        )

    def test_wrong_pending_id_is_not_applied(self, db):
        pending = self._pending(db, "p-wrong", "t-wrong")
        worktree = get_or_create_worktree("t-wrong")
        sha = subprocess.check_output(
            ["git", "-c", "user.email=g@l", "-c", "user.name=g", "commit", "--allow-empty", "-m", "seed"],
            cwd=worktree,
            text=True,
        )
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=worktree, text=True).strip()
        self._write_marker(
            "t-wrong",
            "p-wrong",
            {"pending_id": pending.id + 99, "commit_sha": head, "preview_id": "p-wrong"},
        )
        abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = _details(db)
        assert not any(
            d.get("pending_id") == pending.id and d.get("outcome") == "applied" for d in outcomes
        )
        assert any(
            d.get("pending_id") == pending.id and d.get("outcome") == "abandoned" for d in outcomes
        )
        assert sha is not None

    def test_bogus_sha_is_not_applied(self, db):
        pending = self._pending(db, "p-bogus", "t-bogus")
        self._write_marker(
            "t-bogus",
            "p-bogus",
            {
                "pending_id": pending.id,
                "commit_sha": "deadbeef" * 5,
                "preview_id": "p-bogus",
            },
        )
        abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = _details(db)
        assert not any(
            d.get("pending_id") == pending.id and d.get("outcome") == "applied" for d in outcomes
        )
        assert any(
            d.get("pending_id") == pending.id and d.get("outcome") == "abandoned" for d in outcomes
        )


class TestPhase0GatesW2Round8:
    def test_n4_is_dead_code_removal_not_audit_follow_up(self):
        lines = (REPO_ROOT / "docs" / "phase-0-gates.md").read_text().splitlines()
        line34 = lines[33]
        line55 = lines[54]
        dead = next(line for line in lines if "try_connect" in line)
        assert "Plumb N4" not in line34
        assert "Plumb N4" not in line55
        assert "Post-stream chat.dispatch audit / citation follow-up" in line55
        assert "Plumb N4" in dead
        assert "try_connect" in dead


class TestComposeOverlayLookoutR71:
    def test_gantry_start_accepts_repeatable_compose_file(self):
        text = (REPO_ROOT / "scripts" / "gantry_start.py").read_text()
        assert "--compose-file" in text or '"-f"' in text
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--help"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0
        assert "--compose-file" in proc.stdout or "-f" in proc.stdout

    def test_overlay_docs_start_through_gantry_start(self):
        local = (REPO_ROOT / "docs" / "local-testing.md").read_text()
        readme = (REPO_ROOT / "README.md").read_text()
        egress = (REPO_ROOT / "docker-compose.egress.yml").read_text()
        grok = (REPO_ROOT / "docker-compose.grok.yml").read_text()
        assert "docker compose -f docker-compose.yml -f docker-compose.egress.yml up" not in local
        assert "docker compose -f docker-compose.yml -f docker-compose.grok.yml up" not in local
        assert "gantry-start" in local
        assert "docker compose -f docker-compose.yml -f docker-compose.egress.yml up" not in readme
        assert "gantry-start" in readme
        assert "gantry-start" in egress
        assert "gantry-start" in grok
        assert "LTM" in local or "LTM" in egress


class TestTimeoutCapR73:
    def test_timeout_above_max_falls_back_or_fails_closed(self, tmp_path):
        from scripts import gantry_start as gs

        os.environ["GANTRY_FW_GATE_TIMEOUT_SECONDS"] = "9999"
        try:
            value = gs._fw_gate_timeout_seconds()
        finally:
            os.environ.pop("GANTRY_FW_GATE_TIMEOUT_SECONDS", None)
        assert value == gs.DEFAULT_FW_GATE_TIMEOUT_SECONDS or value <= 300
        assert value <= 300

    def test_invalid_timeout_falls_back(self):
        from scripts import gantry_start as gs

        os.environ["GANTRY_FW_GATE_TIMEOUT_SECONDS"] = "nope"
        try:
            assert gs._fw_gate_timeout_seconds() == gs.DEFAULT_FW_GATE_TIMEOUT_SECONDS
        finally:
            os.environ.pop("GANTRY_FW_GATE_TIMEOUT_SECONDS", None)


class TestWikiHistoricalBanner:
    def test_wiki_pages_with_compose_up_have_historical_banner(self):
        wiki = REPO_ROOT / "docs" / "wiki"
        missing = []
        for path in sorted(wiki.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            if "docker compose up" in text or "docker-compose up" in text:
                if "historical" not in text.lower() or "gantry-start" not in text:
                    missing.append(path.name)
        assert missing == []
