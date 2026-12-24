"""Round 6: append-only apply audit, concurrency, path tildes, firewall gate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.audit_event import AuditEvent  # noqa: E402
from backend.services.audit_service import (  # noqa: E402
    abandon_stale_pending_apply_results,
    append_apply_outcome,
    ensure_pending_apply_result,
    find_applied_marker,
    find_pending_apply_result,
    get_pending_abandon_seconds,
    record_applied_marker,
)
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    DEFAULT_PREVIEW_TTL_SECONDS,
    reset_preview_store,
)
from backend.services.runner.task_store import reset_task_store  # noqa: E402
from backend.config import settings  # noqa: E402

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
        email="admin6@test.com", password="password12345", display_name="a", role="admin"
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
    return planned.json()


def _approve(client, preview):
    return client.post(
        f"/api/tasks/previews/{preview['preview_id']}/approve",
        json={"content_hash": preview["content_hash"], "confirm": True},
    )


def _details(db, action="runner.apply_result"):
    rows = db.query(AuditEvent).filter_by(action=action).order_by(AuditEvent.id).all()
    return [(r, json.loads(r.detail) if r.detail else {}) for r in rows]


class TestAppendOnlyAuditR51:
    def test_pending_row_is_never_updated_in_place(self, db):
        pending = ensure_pending_apply_result(
            db, detail={"preview_id": "p-append", "task_id": "t1", "outcome": "pending"}
        )
        original = pending.detail
        append_apply_outcome(db, pending, detail={"outcome": "applied"})
        db.expire_all()
        again = db.query(AuditEvent).filter_by(id=pending.id).one()
        assert again.detail == original
        assert json.loads(again.detail)["outcome"] == "pending"

    def test_outcome_row_references_pending_id(self, db):
        pending = ensure_pending_apply_result(
            db, detail={"preview_id": "p-ref", "outcome": "pending"}
        )
        append_apply_outcome(db, pending, detail={"outcome": "noop"})
        rows = _details(db)
        outcomes = [d for _, d in rows if d.get("outcome") == "noop"]
        assert len(outcomes) == 1
        assert outcomes[0]["pending_id"] == pending.id

    def test_reconcile_abandons_only_when_no_outcome(self, db):
        open_pending = ensure_pending_apply_result(
            db, detail={"preview_id": "open", "outcome": "pending"}
        )
        closed_pending = ensure_pending_apply_result(
            db, detail={"preview_id": "closed", "outcome": "pending"}
        )
        append_apply_outcome(db, closed_pending, detail={"outcome": "applied"})
        n = abandon_stale_pending_apply_results(db, older_than_seconds=0)
        assert n == 1
        db.expire_all()
        abandoned = [
            d for _, d in _details(db)
            if d.get("outcome") == "abandoned"
        ]
        assert len(abandoned) == 1
        assert abandoned[0]["pending_id"] == open_pending.id
        assert find_pending_apply_result(db, "closed") is None

    def test_reconcile_applied_marker_not_abandoned(self, db):
        pending = ensure_pending_apply_result(
            db, detail={"preview_id": "ok-apply", "task_id": "t", "outcome": "pending"}
        )
        record_applied_marker(
            db, pending_id=pending.id, preview_id="ok-apply", task_id="t"
        )
        n = abandon_stale_pending_apply_results(db, older_than_seconds=0)
        assert n == 1
        db.expire_all()
        outcomes = [d.get("outcome") for _, d in _details(db)]
        assert "abandoned" not in outcomes
        applied = [d for _, d in _details(db) if d.get("outcome") == "applied"]
        assert applied and applied[0]["pending_id"] == pending.id
        assert applied[0].get("audit_incomplete") is True

    def test_finalize_write_failure_after_apply_not_abandoned(self, db, monkeypatch):
        """Lookout R5-2: successful apply + failed outcome write must not abandon."""
        _, token = _admin(db)
        client = _client(token)
        data = _plan(client)
        preview = data["preview"]

        def boom(*args, **kwargs):
            detail = kwargs.get("detail") or {}
            if kwargs.get("fail_closed") and detail.get("outcome") in ("applied", "noop"):
                from backend.services.audit_service import AuditWriteError

                raise AuditWriteError("outcome down")
            return append_apply_outcome(*args, **kwargs)

        monkeypatch.setattr("backend.routers.tasks.append_apply_outcome", boom)
        resp = _approve(client, preview)
        assert resp.status_code == 200
        assert resp.json().get("audit_incomplete") is True
        db.expire_all()
        pending = find_pending_apply_result(db, preview["preview_id"])
        # Outcome write failed, so pending may still look open — marker must exist.
        pending_id = pending.id if pending is not None else None
        marker = find_applied_marker(db, pending_id=pending_id) if pending_id else None
        if marker is None and pending is None:
            markers = [
                e for e in db.query(AuditEvent).all() if e.action == "runner.apply_applied"
            ]
            marker = markers[0] if markers else None
        assert marker is not None
        n = abandon_stale_pending_apply_results(db, older_than_seconds=0)
        db.expire_all()
        outcomes = [d.get("outcome") for _, d in _details(db)]
        assert "abandoned" not in outcomes
        if pending is not None or n:
            applied = [d for _, d in _details(db) if d.get("outcome") == "applied"]
            assert applied
            assert applied[-1].get("audit_incomplete") is True


class TestAbandonAgeR53:
    def test_default_cutoff_is_900(self, monkeypatch):
        monkeypatch.delenv("GANTRY_PENDING_ABANDON_SECONDS", raising=False)
        assert get_pending_abandon_seconds() == 900

    def test_cutoff_configurable(self, monkeypatch):
        monkeypatch.setenv("GANTRY_PENDING_ABANDON_SECONDS", "30")
        assert get_pending_abandon_seconds() == 30

    def test_startup_default_does_not_abandon_fresh_pending(self, db):
        pending = ensure_pending_apply_result(
            db, detail={"preview_id": "fresh-default", "outcome": "pending"}
        )
        pending.timestamp = datetime.now(timezone.utc) - timedelta(seconds=10)
        db.add(pending)
        db.commit()
        assert abandon_stale_pending_apply_results(db) == 0
        assert find_pending_apply_result(db, "fresh-default") is not None


class TestConcurrentApproveR51:
    def test_concurrent_approvals_leave_no_orphan_pending(self, tmp_path):
        engine = create_engine(
            f"sqlite:///{tmp_path / 'concurrent.db'}",
            connect_args={"check_same_thread": False, "timeout": 30},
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
        db = maker()
        try:
            _, token = _admin(db)
            client = _client(token)
            data = _plan(client)
            preview = data["preview"]
            results: list[tuple[int, str]] = []
            barrier = threading.Barrier(2)

            def worker():
                c = _client(token)
                barrier.wait()
                resp = _approve(c, preview)
                results.append((resp.status_code, resp.text[:200]))

            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [pool.submit(worker) for _ in range(2)]
                for fut in futs:
                    fut.result()
            codes = [code for code, _ in results]
            assert codes.count(200) == 1, results
            assert all(code in (200, 409) for code in codes), results
            db.expire_all()
            pending_rows = [
                (r, d) for r, d in _details(db) if d.get("outcome") == "pending"
            ]
            closed_ids = {
                d.get("pending_id")
                for _, d in _details(db)
                if d.get("pending_id") is not None and d.get("outcome") != "pending"
            }
            for row, _ in pending_rows:
                assert row.id in closed_ids
        finally:
            db.close()
            app.dependency_overrides.pop(get_db, None)
            Base.metadata.drop_all(bind=engine)
            engine.dispose()


class TestPathLookalikesR55:
    @pytest.mark.parametrize(
        "value",
        [
            "docs/\uff5e/id_rsa",
            "docs/\u02dc/secret",
            "docs/\u2053/secret",
            "docs/\u223d/secret",
            "docs/\u301c/secret",
            "docs/~/secret",
            "a/\u02f7/b",
        ],
    )
    def test_later_segment_tilde_rejected(self, value, tmp_path, monkeypatch):
        from backend.routers.mcp import assert_mcp_read_path_safe

        monkeypatch.setattr(settings, "mcp_read_roots", [str(tmp_path)])
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"note": value})
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe({"path": value})


class TestFirewallGate:
    def _env(self, tmp_path, **extra):
        env = os.environ.copy()
        env["GANTRY_RUNNER_TOKEN"] = "r" * 32
        env["GANTRY_APPLY_TOKEN"] = "a" * 32
        env.pop("GANTRY_INTERNAL_TOKEN", None)
        env.pop("GANTRY_SKIP_FW_GATE", None)
        fake_docker = tmp_path / "docker"
        fake_docker.write_text("#!/bin/sh\nexit 0\n")
        fake_docker.chmod(0o755)
        env["PATH"] = f"{tmp_path}{os.pathsep}" + env.get("PATH", "")
        env.update(extra)
        return env

    def test_gate_pass(self, tmp_path):
        gate = tmp_path / "gate.py"
        gate.write_text("raise SystemExit(0)\n")
        env = self._env(tmp_path, GANTRY_FW_GATE_PATH=str(gate))
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_gate_fail(self, tmp_path):
        gate = tmp_path / "gate.py"
        gate.write_text("raise SystemExit(7)\n")
        env = self._env(tmp_path, GANTRY_FW_GATE_PATH=str(gate))
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "fail closed" in proc.stderr.lower() or "exited 7" in proc.stderr

    def test_gate_missing(self, tmp_path):
        missing = tmp_path / "no-such-gate.py"
        env = self._env(tmp_path, GANTRY_FW_GATE_PATH=str(missing))
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "not found" in proc.stderr.lower()
        assert "fail closed" in proc.stderr.lower()
