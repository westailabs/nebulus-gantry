"""Round 7: start-path gate, crash-window reconcile, skip/timeout, PYTHONPATH."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.config import settings  # noqa: E402
from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.audit_event import AuditEvent  # noqa: E402
from backend.services.audit_service import (  # noqa: E402
    abandon_stale_pending_apply_results,
    ensure_pending_apply_result,
    find_applied_marker,
    find_pending_apply_result,
    record_applied_marker,
)
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    DEFAULT_PREVIEW_TTL_SECONDS,
    reset_preview_store,
)
from backend.services.runner.task_store import reset_task_store  # noqa: E402
from backend.services.runner.worktree import worktree_path_for  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    maker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        session = maker()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    session = maker()
    try:
        yield session
    finally:
        session.close()
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture(autouse=True)
def runner_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "worktree_root", str(tmp_path / "worktrees"))
    monkeypatch.setattr(settings, "runner_adapter", "mock")
    monkeypatch.setenv("GANTRY_ENV", "dev")
    monkeypatch.setattr(settings, "runner_url", "")
    monkeypatch.setattr(settings, "apply_url", "")
    monkeypatch.setattr(settings, "preview_ttl_seconds", DEFAULT_PREVIEW_TTL_SECONDS)
    reset_task_store()
    reset_preview_store()
    yield
    reset_task_store()
    reset_preview_store()


def _admin(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="admin7@test.com", password="password12345", display_name="a", role="admin"
    )
    return user, auth.create_session(user.id)


def _client(token):
    client = TestClient(app)
    client.cookies.set("session_token", token)
    return client


def _plan(client):
    task = client.post("/api/tasks/", json={"prompt": "add a mock file"})
    assert task.status_code == 201, task.text
    planned = client.post(f"/api/tasks/{task.json()['id']}/plan")
    assert planned.status_code == 200, planned.text
    return task.json()["id"], planned.json()


def _approve(client, preview):
    return client.post(
        f"/api/tasks/previews/{preview['preview_id']}/approve",
        json={"content_hash": preview["content_hash"], "confirm": True},
    )


def _details(db, action="runner.apply_result"):
    rows = db.query(AuditEvent).filter_by(action=action).order_by(AuditEvent.id).all()
    return [(r, json.loads(r.detail) if r.detail else {}) for r in rows]


def _start_env(tmp_path, **extra):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["GANTRY_RUNNER_TOKEN"] = "r" * 32
    env["GANTRY_APPLY_TOKEN"] = "a" * 32
    env.pop("GANTRY_INTERNAL_TOKEN", None)
    env.pop("GANTRY_SKIP_FW_GATE", None)
    fake_docker = tmp_path / "docker"
    fake_docker.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = volume ]; then\n"
        "  mkdir -p \"$GANTRY_FAKE_VOLUME_MOUNT\"\n"
        "  if [ \"$2\" = inspect ]; then echo \"$GANTRY_FAKE_VOLUME_MOUNT\"; fi\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = run ]; then\n"
        "  if [ \"${GANTRY_FAKE_VOLUME_FAIL:-}\" = 1 ]; then echo volume missing >&2; exit 1; fi\n"
        "  mkdir -p \"$GANTRY_FAKE_VOLUME_MOUNT\"\n"
        "  shift\n"
        "  while [ \"$#\" -gt 0 ]; do\n"
        "    case \"$1\" in\n"
        "      --rm) shift ;;\n"
        "      --network|--pull|--user|-u|-v|--volume|-e|--env|-w|--workdir) shift; shift ;;\n"
        "      -*) shift ;;\n"
        "      *) break ;;\n"
        "    esac\n"
        "  done\n"
        "  if [ \"$#\" -gt 0 ]; then shift; fi\n"
        "  for arg in \"$@\"; do\n"
        "    case \"$arg\" in\n"
        "      /app/data/*) arg=\"$GANTRY_FAKE_VOLUME_MOUNT/${arg#/app/data/}\" ;;\n"
        "      /data/*) arg=\"$GANTRY_FAKE_VOLUME_MOUNT/${arg#/data/}\" ;;\n"
        "    esac\n"
        "    set -- \"$@\" \"$arg\"\n"
        "    shift\n"
        "  done\n"
        "  exec \"$@\"\n"
        "fi\n"
        "exit 0\n"
    )
    fake_docker.chmod(0o755)
    volume = tmp_path / "gantry-data-volume"
    volume.mkdir(exist_ok=True)
    env["PATH"] = f"{tmp_path}{os.pathsep}" + env.get("PATH", "")
    env["GANTRY_DATA_VOLUME"] = "gantry-data"
    env["GANTRY_FAKE_VOLUME_MOUNT"] = str(volume)
    env.update(extra)
    return env


class TestStartPathLookoutR61:
    def test_bin_gantry_start_invokes_gantry_start_py(self):
        text = (REPO_ROOT / "bin" / "gantry").read_text()
        start_block = text.split("start)")[1].split(";;")[0]
        assert "gantry_start.py" in start_block or "gantry-start" in start_block
        assert "docker compose" not in start_block

    def test_readme_and_local_testing_point_at_gantry_start(self):
        readme = (REPO_ROOT / "README.md").read_text()
        local = (REPO_ROOT / "docs" / "local-testing.md").read_text()
        assert "docker compose up --build" not in readme.split("### 2. Run with Docker")[1].split("### 3.")[0]
        assert "gantry-start" in readme or "gantry_start.py" in readme
        assert "docker compose up --build -d" not in local
        assert "./scripts/gantry-start --detach" in local


class TestCrashWindowPlumbR61:
    def test_crash_after_apply_before_marker_not_abandoned(self, db, monkeypatch):
        """Successful apply + crash before audit marker must not reconcile as abandoned."""
        _, token = _admin(db)
        client = _client(token)
        task_id, data = _plan(client)
        preview = data["preview"]

        def crash_before_marker(*args, **kwargs):
            raise RuntimeError("simulated crash before applied marker")

        monkeypatch.setattr("backend.routers.tasks.record_applied_marker", crash_before_marker)
        with pytest.raises(RuntimeError, match="simulated crash"):
            _approve(client, preview)

        worktree = worktree_path_for(task_id)
        marker_file = worktree / ".git" / "gantry" / f"applied-{preview['preview_id']}.json"
        assert marker_file.is_file(), "apply side effect must be durable before the crash window"
        db.expire_all()
        pending = find_pending_apply_result(db, preview["preview_id"])
        assert pending is not None
        assert find_applied_marker(db, pending_id=pending.id) is None

        abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = [d.get("outcome") for _, d in _details(db)]
        assert "abandoned" not in outcomes
        applied = [d for _, d in _details(db) if d.get("outcome") == "applied"]
        assert applied
        assert applied[-1].get("pending_id") == pending.id
        assert applied[-1].get("audit_incomplete") is True


class TestAppliedMarkerPendingIdR64:
    def test_marker_matched_by_pending_id_not_preview_id(self, db):
        first = ensure_pending_apply_result(
            db, detail={"preview_id": "same-preview", "task_id": "t", "outcome": "pending"}
        )
        record_applied_marker(
            db, pending_id=first.id, preview_id="same-preview", task_id="t"
        )
        from backend.services.audit_service import append_apply_outcome

        append_apply_outcome(db, first, detail={"outcome": "applied"})
        second = ensure_pending_apply_result(
            db, detail={"preview_id": "same-preview", "task_id": "t", "outcome": "pending"}
        )
        assert second.id != first.id
        assert find_applied_marker(db, pending_id=second.id) is None
        n = abandon_stale_pending_apply_results(db, older_than_seconds=0)
        assert n == 1
        db.expire_all()
        abandoned = [d for _, d in _details(db) if d.get("outcome") == "abandoned"]
        assert len(abandoned) == 1
        assert abandoned[0]["pending_id"] == second.id


class TestInProgressAbandonR65:
    def test_in_progress_pending_not_abandoned_then_applied(self, db):
        from backend.routers import tasks as tasks_mod

        pending = ensure_pending_apply_result(
            db, detail={"preview_id": "slow-apply", "task_id": "t-slow", "outcome": "pending"}
        )
        tasks_mod.mark_apply_in_progress(pending.id, "slow-apply")
        try:
            n = abandon_stale_pending_apply_results(db, older_than_seconds=0)
            assert n == 0
            assert find_pending_apply_result(db, "slow-apply") is not None
        finally:
            tasks_mod.clear_apply_in_progress(pending.id, "slow-apply")
        record_applied_marker(
            db, pending_id=pending.id, preview_id="slow-apply", task_id="t-slow"
        )
        from backend.services.audit_service import append_apply_outcome

        append_apply_outcome(db, pending, detail={"outcome": "applied"})
        outcomes = [d.get("outcome") for _, d in _details(db)]
        assert outcomes.count("abandoned") == 0
        assert "applied" in outcomes


class TestApproveLockCleanupR66:
    def test_lock_removed_after_approve_and_deny(self, db):
        from backend.routers import tasks as tasks_mod

        _, token = _admin(db)
        client = _client(token)
        _, data = _plan(client)
        preview = data["preview"]
        resp = _approve(client, preview)
        assert resp.status_code == 200, resp.text
        assert preview["preview_id"] not in tasks_mod._approve_locks

        _, data2 = _plan(client)
        preview2 = data2["preview"]
        denied = client.post(f"/api/tasks/previews/{preview2['preview_id']}/deny")
        assert denied.status_code == 200
        assert preview2["preview_id"] not in tasks_mod._approve_locks

    def test_deny_waits_on_same_preview_lock(self, db):
        from backend.routers import tasks as tasks_mod

        _, token = _admin(db)
        client = _client(token)
        _, data = _plan(client)
        preview = data["preview"]
        lock = tasks_mod.acquire_preview_lock_for_test(preview["preview_id"])
        held = threading.Event()
        release = threading.Event()

        def holder():
            with lock:
                held.set()
                release.wait(timeout=5)

        thread = threading.Thread(target=holder)
        thread.start()
        assert held.wait(timeout=2)
        result: dict[str, int] = {}

        def deny():
            c = _client(token)
            result["code"] = c.post(
                f"/api/tasks/previews/{preview['preview_id']}/deny"
            ).status_code

        waiter = threading.Thread(target=deny)
        waiter.start()
        waiter.join(timeout=0.4)
        assert waiter.is_alive(), "deny must block while the preview lock is held"
        release.set()
        waiter.join(timeout=5)
        thread.join(timeout=5)
        assert result.get("code") == 200


class TestFirewallSkipAndTimeoutPlumbR62:
    def test_skip_true_does_not_bypass(self, tmp_path):
        missing = tmp_path / "no-such-gate.py"
        env = _start_env(
            tmp_path,
            GANTRY_FW_GATE_PATH=str(missing),
            GANTRY_SKIP_FW_GATE="true",
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "not found" in proc.stderr.lower()

    def test_skip_yes_does_not_bypass(self, tmp_path):
        missing = tmp_path / "no-such-gate.py"
        env = _start_env(
            tmp_path,
            GANTRY_FW_GATE_PATH=str(missing),
            GANTRY_SKIP_FW_GATE="yes",
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0

    def test_skip_exact_1_warns_and_writes_audit(self, tmp_path):
        env = _start_env(tmp_path, GANTRY_SKIP_FW_GATE="1")
        volume = Path(env["GANTRY_FAKE_VOLUME_MOUNT"])
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        combined = proc.stdout + proc.stderr
        assert "WARNING" in combined
        assert "GANTRY_SKIP_FW_GATE" in combined
        engine = create_engine(f"sqlite:///{volume / 'gantry.db'}")
        with engine.connect() as conn:
            rows = conn.exec_driver_sql(
                "SELECT action, detail FROM audit_events"
            ).fetchall()
        engine.dispose()
        assert rows, "skip must write an audit row"
        assert any("fw_gate" in (action or "") or "skip" in (action or "") for action, _ in rows)

    def test_gate_timeout_fails_closed(self, tmp_path):
        gate = tmp_path / "slow_gate.py"
        gate.write_text("import time\ntime.sleep(30)\n")
        env = _start_env(
            tmp_path,
            GANTRY_FW_GATE_PATH=str(gate),
            GANTRY_FW_GATE_TIMEOUT_SECONDS="1",
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode != 0
        assert "timeout" in (proc.stderr + proc.stdout).lower() or "fail closed" in proc.stderr.lower()


class TestGantryStartPythonPathPlumbR63:
    def test_gantry_start_without_pythonpath(self, tmp_path):
        env = _start_env(tmp_path)
        env.pop("PYTHONPATH", None)
        gate = tmp_path / "gate.py"
        gate.write_text("raise SystemExit(0)\n")
        env["GANTRY_FW_GATE_PATH"] = str(gate)
        proc = subprocess.run(
            [str(REPO_ROOT / "scripts" / "gantry-start"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert "UnboundLocalError" not in proc.stderr
        assert "No module named 'backend'" not in proc.stderr
        assert proc.returncode == 0, proc.stdout + proc.stderr


class TestPhase0GatesW2:
    def test_line_55_does_not_mislable_n4_as_post_stream_audit(self):
        lines = (REPO_ROOT / "docs" / "phase-0-gates.md").read_text().splitlines()
        line55 = lines[54]
        # W2: line 55 is the audit/citation follow-up and must not carry Plumb N4.
        assert "Plumb N4" not in line55
        assert "Post-stream chat.dispatch audit / citation follow-up" in line55
        dead = next(line for line in lines if "try_connect" in line)
        assert "Plumb N4" in dead
        text = "\n".join(lines)
        assert "chat.dispatch" in text
        assert "<think>" in text
