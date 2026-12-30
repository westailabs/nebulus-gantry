"""Phase 1A runner: plan -> frozen preview -> approve/deny -> apply once."""
import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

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
from backend.services.audit_service import AuditWriteError  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.cli_command_builder import build_cli_command  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    DEFAULT_PREVIEW_TTL_SECONDS,
    PreviewDenied,
    PreviewExpired,
    get_preview_store,
    get_preview_ttl_seconds,
    reset_preview_store,
    utcnow,
)
from backend.services.runner.adapters import get_adapter  # noqa: E402
from backend.services.runner.adapters.grok import GrokAdapter, parse_grok_plan  # noqa: E402
from backend.services.runner.adapters.local import LocalAdapter  # noqa: E402
from backend.services.runner.adapters.mock import MOCK_FILENAME, MockAdapter  # noqa: E402
from backend.services.runner.apply_service import apply_diff  # noqa: E402
from backend.services.runner.diffs import diff_paths, make_file_diff  # noqa: E402
from backend.services.runner.errors import (  # noqa: E402
    ApplyError,
    InvalidDiffError,
    RunnerBinaryNotFound,
    RunnerError,
)
from backend.services.runner.task_store import TaskStore, reset_task_store  # noqa: E402
from backend.services.runner.worktree import get_or_create_worktree  # noqa: E402


@pytest.fixture(autouse=True)
def runner_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "worktree_root", str(tmp_path / "worktrees"))
    monkeypatch.setenv("GANTRY_PLAN_ROOT", str(tmp_path / "plans"))
    monkeypatch.setattr(settings, "runner_adapter", "mock")
    monkeypatch.setenv("GANTRY_ENV", "dev")
    monkeypatch.setattr(settings, "runner_url", "")
    monkeypatch.setattr(settings, "apply_url", "")
    monkeypatch.setattr(settings, "internal_token", "")
    monkeypatch.setattr(settings, "preview_ttl_seconds", DEFAULT_PREVIEW_TTL_SECONDS)
    reset_task_store()
    reset_preview_store()
    yield
    reset_task_store()
    reset_preview_store()


@pytest.fixture(autouse=True)
def setup_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    maker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = maker()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield maker
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db(setup_db):
    session = setup_db()
    try:
        yield session
    finally:
        session.close()


def _make_user(db, email, role):
    auth = AuthService(db)
    user = auth.create_user(email=email, password="password12345", display_name=email, role=role)
    return user, auth.create_session(user.id)


@pytest.fixture
def owner(db):
    # Plan/approve/deny are admin-only (P20-6); the "owner" in these tests is an admin.
    return _make_user(db, "owner@test.com", "admin")


@pytest.fixture
def other(db):
    return _make_user(db, "other@test.com", "user")


@pytest.fixture
def admin(db):
    return _make_user(db, "admin@test.com", "admin")


@pytest.fixture
def regular(db):
    return _make_user(db, "regular@test.com", "user")


def _client(token):
    client = TestClient(app)
    client.cookies.set("session_token", token)
    return client


def _plan(client, prompt="add a mock file"):
    task = client.post("/api/tasks/", json={"prompt": prompt})
    assert task.status_code == 201, task.text
    task_id = task.json()["id"]
    planned = client.post(f"/api/tasks/{task_id}/plan")
    assert planned.status_code == 200, planned.text
    return task_id, planned.json()


def _approve(client, preview, confirm=True, content_hash=None):
    return client.post(
        f"/api/tasks/previews/{preview['preview_id']}/approve",
        json={"content_hash": content_hash or preview["content_hash"], "confirm": confirm},
    )


def _mock_file(preview) -> Path:
    return Path(preview["payload"]["worktree_path"]) / MOCK_FILENAME


def _actions(db):
    db.expire_all()
    return [e.action for e in db.query(AuditEvent).order_by(AuditEvent.id).all()]


class TestPlanOnly:
    def test_plan_creates_preview_without_applying_or_approving(self, owner):
        client = _client(owner[1])
        task_id, data = _plan(client)
        preview = data["preview"]
        assert preview["state"] == "created"
        assert preview["action_type"] == "runner.plan_apply"
        assert preview["task_id"] == task_id
        assert MOCK_FILENAME in preview["diff"]
        assert preview["payload"]["diff"] == preview["diff"]
        assert preview["payload"]["plan"]["steps"]
        assert data["task"]["status"] == "planned"
        assert data["task"]["preview_id"] == preview["preview_id"]
        assert not _mock_file(preview).exists()

    def test_requires_login(self):
        client = TestClient(app)
        assert client.post("/api/tasks/", json={"prompt": "x"}).status_code == 401
        assert client.get("/api/tasks/abc").status_code == 401

    def test_get_task_and_preview(self, owner):
        client = _client(owner[1])
        task_id, data = _plan(client)
        assert client.get(f"/api/tasks/{task_id}").json()["id"] == task_id
        got = client.get(f"/api/tasks/previews/{data['preview']['preview_id']}").json()
        assert got["diff"] == data["preview"]["diff"]
        assert got["expired"] is False

    def test_other_user_cannot_see_or_decide_but_admin_can(self, owner, other, admin):
        _, data = _plan(_client(owner[1]))
        preview = data["preview"]
        intruder = _client(other[1])
        assert intruder.get(f"/api/tasks/previews/{preview['preview_id']}").status_code == 403
        assert intruder.post(f"/api/tasks/previews/{preview['preview_id']}/deny").status_code == 403
        assert _approve(intruder, preview).status_code == 403
        assert intruder.get(f"/api/tasks/{data['task']['id']}").status_code == 403
        assert _client(admin[1]).get(f"/api/tasks/previews/{preview['preview_id']}").status_code == 200

    def test_non_admin_cannot_create_plan_or_approve(self, regular, owner):
        client = _client(regular[1])
        assert client.post("/api/tasks/", json={"prompt": "x"}).status_code == 403
        _, data = _plan(_client(owner[1]))
        preview = data["preview"]
        assert client.post(f"/api/tasks/{data['task']['id']}/plan").status_code == 403
        assert _approve(client, preview).status_code == 403
        # Non-admins may still view tasks they own — but this task is owned by admin.
        assert client.get(f"/api/tasks/{data['task']['id']}").status_code == 403

    def test_admin_may_approve_another_users_preview(self, owner, admin):
        _, data = _plan(_client(owner[1]))
        resp = _approve(_client(admin[1]), data["preview"])
        assert resp.status_code == 200, resp.text
        assert _mock_file(data["preview"]).exists()

    def test_unknown_task_and_preview(self, owner):
        client = _client(owner[1])
        assert client.get("/api/tasks/nope").status_code == 404
        assert client.get("/api/tasks/previews/nope").status_code == 404

    def test_empty_prompt_rejected(self, owner):
        assert _client(owner[1]).post("/api/tasks/", json={"prompt": ""}).status_code == 422


class TestDeny:
    def test_deny_leaves_workspace_unchanged(self, owner):
        client = _client(owner[1])
        task_id, data = _plan(client)
        preview = data["preview"]
        resp = client.post(f"/api/tasks/previews/{preview['preview_id']}/deny")
        assert resp.status_code == 200, resp.text
        assert resp.json()["state"] == "denied"
        worktree = Path(preview["payload"]["worktree_path"])
        assert not (worktree / MOCK_FILENAME).exists()
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=worktree, capture_output=True, text=True, check=True,
        )
        assert status.stdout.strip() == ""
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "denied"

    def test_cannot_approve_after_deny(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        client.post(f"/api/tasks/previews/{preview['preview_id']}/deny")
        resp = _approve(client, preview)
        assert resp.status_code == 409
        assert not _mock_file(preview).exists()

    def test_deny_is_idempotent(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        pid = data["preview"]["preview_id"]
        assert client.post(f"/api/tasks/previews/{pid}/deny").status_code == 200
        assert client.post(f"/api/tasks/previews/{pid}/deny").status_code == 200


class TestApprove:
    def test_approve_applies_exactly_the_previewed_diff_once(self, owner):
        client = _client(owner[1])
        task_id, data = _plan(client)
        preview = data["preview"]
        resp = _approve(client, preview)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["result"]["applied"] is True
        assert body["result"]["paths"] == [MOCK_FILENAME]
        assert body["preview"]["state"] == "consumed"
        assert body["task"]["status"] == "applied"
        expected = "".join(
            line[1:] for line in preview["diff"].splitlines(keepends=True) if line.startswith("+")
            and not line.startswith("+++")
        )
        assert _mock_file(preview).read_text() == expected
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "applied"

    def test_confirm_is_required(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        assert _approve(client, preview, confirm=False).status_code == 400
        assert client.post(
            f"/api/tasks/previews/{preview['preview_id']}/approve",
            json={"content_hash": preview["content_hash"]},
        ).status_code == 400
        assert not _mock_file(preview).exists()
        assert client.get(f"/api/tasks/previews/{preview['preview_id']}").json()["state"] == "created"

    def test_wrong_hash_rejected(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        resp = _approve(client, data["preview"], content_hash="0" * 64)
        assert resp.status_code == 400
        assert not _mock_file(data["preview"]).exists()

    def test_replay_does_nothing(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        assert _approve(client, preview).status_code == 200
        target = _mock_file(preview)
        before = (target.read_text(), target.stat().st_mtime_ns)
        replay = _approve(client, preview)
        assert replay.status_code == 409
        assert (target.read_text(), target.stat().st_mtime_ns) == before

    def test_apply_service_is_idempotent_per_preview(self, owner):
        task_id = "task-idempotent"
        worktree = get_or_create_worktree(task_id)
        diff = make_file_diff(MOCK_FILENAME, None, "one\n")
        first = apply_diff("prev-1", diff, str(worktree))
        assert first.applied and not first.already_applied
        again = apply_diff("prev-1", diff, str(worktree))
        assert not again.applied and again.already_applied
        assert again.post_hash == first.post_hash
        assert (worktree / MOCK_FILENAME).read_text() == "one\n"
        with pytest.raises(ApplyError):
            apply_diff("prev-1", make_file_diff(MOCK_FILENAME, "one\n", "two\n"), str(worktree))

    def test_expired_preview_rejected(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        stored = get_preview_store().get(preview["preview_id"])
        stored.expires_at = utcnow() - timedelta(seconds=1)
        resp = _approve(client, preview)
        assert resp.status_code == 410
        assert not _mock_file(preview).exists()
        assert client.post(f"/api/tasks/previews/{preview['preview_id']}/deny").status_code == 410
        assert client.get(f"/api/tasks/previews/{preview['preview_id']}").json()["expired"] is True

    def test_second_plan_after_deny_can_be_approved(self, owner):
        client = _client(owner[1])
        task_id, first = _plan(client)
        client.post(f"/api/tasks/previews/{first['preview']['preview_id']}/deny")
        second = client.post(f"/api/tasks/{task_id}/plan").json()
        assert second["preview"]["preview_id"] != first["preview"]["preview_id"]
        assert _approve(client, second["preview"]).status_code == 200
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "applied"

    def test_diff_that_does_not_apply_returns_422_and_consumes(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        _mock_file(preview).write_text("existing\n")
        resp = _approve(client, preview)
        assert resp.status_code == 422
        assert _mock_file(preview).read_text() == "existing\n"
        assert _approve(client, preview).status_code == 409


class TestAudit:
    def test_audit_shows_run_preview_decision_result(self, owner, db):
        client = _client(owner[1])
        task_id, data = _plan(client)
        assert _approve(client, data["preview"]).status_code == 200
        actions = _actions(db)
        for expected in ("runner.plan", "runner.preview", "runner.approve", "runner.apply", "runner.apply_result"):
            assert expected in actions
        assert actions.index("runner.plan") < actions.index("runner.preview") < actions.index("runner.approve")
        assert actions.index("runner.approve") < actions.index("runner.apply")
        events = client.get(f"/api/tasks/{task_id}/audit").json()["events"]
        actions_seq = [e["action"] for e in events]
        assert actions_seq[0:2] == ["runner.plan", "runner.preview"]
        # Pending apply_result is appended before approve; outcome is a second row (R5-1).
        apply_rows = [e for e in events if e["action"] == "runner.apply_result"]
        assert len(apply_rows) == 2
        pending = next(e for e in apply_rows if e["detail"].get("outcome") == "pending")
        final = next(
            e for e in apply_rows if e["detail"].get("outcome") in ("applied", "noop")
        )
        assert final["detail"].get("pending_id") == pending["id"]
        assert events.index(pending) < actions_seq.index("runner.approve")
        assert actions_seq.index("runner.approve") < actions_seq.index("runner.apply")
        assert events.index(final) > events.index(pending)
        assert all(e["detail"]["task_id"] == task_id for e in events)

    def test_deny_is_audited(self, owner, db):
        client = _client(owner[1])
        _, data = _plan(client)
        client.post(f"/api/tasks/previews/{data['preview']['preview_id']}/deny")
        assert "runner.deny" in _actions(db)

    def test_audit_endpoint_scoped_to_task_and_owner(self, owner, other):
        client = _client(owner[1])
        task_id, _ = _plan(client)
        _plan(client, prompt="another task")
        events = client.get(f"/api/tasks/{task_id}/audit").json()["events"]
        assert {e["detail"]["task_id"] for e in events} == {task_id}
        assert _client(other[1]).get(f"/api/tasks/{task_id}/audit").status_code == 403

    def test_approve_fails_closed_when_audit_fails(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        with patch(
            "backend.routers.tasks.AuditService.record_required",
            side_effect=AuditWriteError("down"),
        ):
            resp = _approve(client, preview)
        assert resp.status_code == 503
        assert not _mock_file(preview).exists()
        assert client.get(f"/api/tasks/previews/{preview['preview_id']}").json()["state"] == "created"
        assert _approve(client, preview).status_code == 200

    def test_apply_audit_failure_rolls_back_approval(self, owner):
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        calls = {"n": 0}

        def flaky(self, action, *args, **kwargs):
            calls["n"] += 1
            if action == "runner.apply":
                raise AuditWriteError("down")

        with patch("backend.routers.tasks.AuditService.record_required", flaky):
            resp = _approve(client, preview)
        assert resp.status_code == 503
        assert not _mock_file(preview).exists()
        state = client.get(f"/api/tasks/previews/{preview['preview_id']}").json()["state"]
        assert state == "created"

    def test_post_apply_result_audit_failure_returns_200_incomplete(self, owner, db):
        """P20-10 / R2-7: apply succeeds; finalize audit fails → 200 + audit_incomplete."""
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]

        def flaky_append(db_arg, pending_event, *, detail, fail_closed=True, **kwargs):
            if fail_closed and detail.get("outcome") in ("applied", "noop"):
                raise AuditWriteError("result audit down")
            from backend.services.audit_service import append_apply_outcome as real

            return real(
                db_arg,
                pending_event,
                detail=detail,
                fail_closed=fail_closed,
                **kwargs,
            )

        with patch("backend.routers.tasks.append_apply_outcome", flaky_append):
            resp = _approve(client, preview)
        assert resp.status_code == 200
        body = resp.json()
        assert body.get("audit_incomplete") is True
        assert _mock_file(preview).exists()
        db.expire_all()
        rows = [
            e for e in db.query(AuditEvent).order_by(AuditEvent.id).all()
            if e.action == "runner.apply_result"
        ]
        pending = next(e for e in rows if json.loads(e.detail).get("outcome") == "pending")
        assert json.loads(pending.detail)["outcome"] == "pending"
        markers = [
            e for e in db.query(AuditEvent).all() if e.action == "runner.apply_applied"
        ]
        assert markers

    def test_409_before_pending_leaves_no_apply_result(self, owner, db):
        """Plumb R4-2: validation failures must not write a pending apply_result."""
        client = _client(owner[1])
        _, data = _plan(client)
        preview = data["preview"]
        client.post(f"/api/tasks/previews/{preview['preview_id']}/deny")
        resp = _approve(client, preview)
        assert resp.status_code == 409
        assert db.query(AuditEvent).filter_by(action="runner.apply_result").count() == 0

    def test_retry_reuses_pending_apply_result_row(self, owner, db):
        """Lookout R4-3: pre-existing pending for preview_id is reused → one final row."""
        from backend.services.audit_service import ensure_pending_apply_result

        client = _client(owner[1])
        task_id, data = _plan(client)
        preview = data["preview"]
        orphan = ensure_pending_apply_result(
            db,
            detail={
                "preview_id": preview["preview_id"],
                "task_id": task_id,
                "outcome": "pending",
            },
        )
        orphan_id = orphan.id
        resp = _approve(client, preview)
        assert resp.status_code == 200
        db.expire_all()
        rows = (
            db.query(AuditEvent)
            .filter_by(action="runner.apply_result")
            .order_by(AuditEvent.id)
            .all()
        )
        pending = next(e for e in rows if e.id == orphan_id)
        assert json.loads(pending.detail)["outcome"] == "pending"
        final = next(
            e for e in rows if json.loads(e.detail).get("outcome") in ("applied", "noop")
        )
        assert json.loads(final.detail)["pending_id"] == orphan_id

    def test_plan_fails_closed_when_audit_fails(self, owner):
        client = _client(owner[1])
        task_id = client.post("/api/tasks/", json={"prompt": "x"}).json()["id"]
        with patch(
            "backend.routers.tasks.AuditService.record_required",
            side_effect=AuditWriteError("down"),
        ):
            resp = client.post(f"/api/tasks/{task_id}/plan")
        assert resp.status_code == 503
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "created"


class TestPreviewStore:
    def test_default_ttl_is_900(self):
        assert DEFAULT_PREVIEW_TTL_SECONDS == 900
        assert get_preview_ttl_seconds() == 900
        preview = get_preview_store().create("x", {"a": 1}, created_by=1)
        assert (preview.expires_at - preview.created_at).total_seconds() == 900

    def test_ttl_configurable(self, monkeypatch):
        monkeypatch.setattr(settings, "preview_ttl_seconds", 30)
        preview = get_preview_store().create("x", {"a": 1}, created_by=1)
        assert (preview.expires_at - preview.created_at).total_seconds() == 30

    def test_ttl_env_parsing(self, monkeypatch):
        from backend.config import Settings

        monkeypatch.setenv("GANTRY_PREVIEW_TTL_SECONDS", "120")
        assert Settings().preview_ttl_seconds == 120
        monkeypatch.setenv("GANTRY_PREVIEW_TTL_SECONDS", "junk")
        assert Settings().preview_ttl_seconds == 900
        monkeypatch.setenv("GANTRY_PREVIEW_TTL_SECONDS", "0")
        assert Settings().preview_ttl_seconds == 900

    def test_deny_state_machine(self):
        store = get_preview_store()
        preview = store.create("x", {"a": 1}, created_by=1, created_by_role="user")
        store.deny(preview.preview_id, actor_id=1, actor_role="user")
        assert store.get(preview.preview_id).state == "denied"
        with pytest.raises(PreviewDenied):
            store.approve(preview.preview_id, actor_id=1, actor_role="user")
        with pytest.raises(PreviewDenied):
            store.consume(preview.preview_id, actor_id=1, actor_role="user", require_approved=False)

    def test_deny_expired_and_foreign(self):
        store = get_preview_store()
        preview = store.create("x", {"a": 1}, created_by=1, created_by_role="user", ttl_seconds=1)
        with pytest.raises(Exception):
            store.deny(preview.preview_id, actor_id=2, actor_role="user")
        with pytest.raises(PreviewExpired):
            store.deny(preview.preview_id, actor_id=1, actor_role="user", now=utcnow() + timedelta(seconds=5))


class TestMockAdapter:
    def test_deterministic_and_does_not_write(self, tmp_path):
        adapter = MockAdapter()
        first = adapter.run_plan("t1", "hello", str(tmp_path))
        second = adapter.run_plan("t1", "hello", str(tmp_path))
        assert first.diff == second.diff
        assert first.steps and first.summary
        assert list(tmp_path.iterdir()) == []
        assert diff_paths(first.diff) == [MOCK_FILENAME]
        assert "new file mode" in first.diff

    def test_modifies_existing_file(self, tmp_path):
        (tmp_path / MOCK_FILENAME).write_text("old\n")
        plan = MockAdapter().run_plan("t1", "hello", str(tmp_path))
        assert "--- a/GANTRY_MOCK.txt" in plan.diff
        assert "-old" not in plan.diff
        assert (tmp_path / MOCK_FILENAME).read_text() == "old\n"

    def test_registry(self):
        assert isinstance(get_adapter("mock"), MockAdapter)
        assert isinstance(get_adapter("grok"), GrokAdapter)
        assert isinstance(get_adapter("local"), LocalAdapter)
        with pytest.raises(RunnerError):
            get_adapter("nope")


class TestGrokAdapter:
    GROK_JSON = json.dumps({
        "summary": "Add a file",
        "steps": ["read", {"title": "write"}],
        "diff": make_file_diff("a.txt", None, "x\n"),
    })

    def test_uses_build_cli_command_in_plan_mode(self, tmp_path):
        completed = subprocess.CompletedProcess([], 0, stdout=self.GROK_JSON, stderr="")
        with patch(
            "backend.services.runner.adapters.grok.build_cli_command",
            wraps=build_cli_command,
        ) as builder, patch(
            "backend.services.runner.adapters.grok.subprocess.run", return_value=completed,
        ) as run:
            plan = GrokAdapter(binary="/mnt/grok").run_plan("t1", "do it", str(tmp_path))
        args, kwargs = builder.call_args
        assert args[:3] == ("grok", "plan", "do it")
        assert kwargs["extra_args"] == ["--output-format", "json"]
        assert kwargs["sandbox"].sandboxed_worktree is True
        assert kwargs["sandbox"].has_write_credentials is False
        argv = run.call_args.args[0]
        assert argv[0] == "/mnt/grok" and argv[1:3] == ["-p", "do it"]
        assert ["--permission-mode", "plan"] == argv[3:5]
        assert "--always-approve" not in argv and "--yolo" not in argv and "bypassPermissions" not in argv
        assert "--output-format" in argv and "json" in argv
        assert run.call_args.kwargs["cwd"] == str(tmp_path)
        assert plan.adapter == "grok"
        assert plan.steps == ["read", "write"]
        assert diff_paths(plan.diff) == ["a.txt"]

    def test_binary_from_settings(self, monkeypatch):
        monkeypatch.setattr(settings, "grok_binary", "/opt/grok")
        assert GrokAdapter().build_argv("p", "/tmp/wt")[0] == "/opt/grok"

    def test_credentials_not_passed_to_cli(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "secret")
        completed = subprocess.CompletedProcess([], 0, stdout=self.GROK_JSON, stderr="")
        with patch("backend.services.runner.adapters.grok.subprocess.run", return_value=completed) as run:
            GrokAdapter(binary="grok").run_plan("t1", "p", str(tmp_path))
        assert "GITHUB_TOKEN" not in run.call_args.kwargs["env"]

    def test_missing_binary_raises_clear_error(self, tmp_path):
        with pytest.raises(RunnerBinaryNotFound, match="GANTRY_GROK_BINARY"):
            GrokAdapter(binary="/definitely/not/grok").run_plan("t1", "p", str(tmp_path))

    def test_nonzero_exit_and_missing_diff(self, tmp_path):
        failed = subprocess.CompletedProcess([], 2, stdout="", stderr="boom")
        with patch("backend.services.runner.adapters.grok.subprocess.run", return_value=failed):
            with pytest.raises(RunnerError, match="boom"):
                GrokAdapter(binary="grok").run_plan("t1", "p", str(tmp_path))
        with pytest.raises(RunnerError, match="unified diff"):
            parse_grok_plan(json.dumps({"summary": "nothing to do"}))

    def test_parse_fenced_diff_in_text(self):
        diff = make_file_diff("b.txt", None, "y\n")
        plan = parse_grok_plan(json.dumps({"result": f"Here:\n```diff\n{diff}```\n"}))
        assert diff_paths(plan.diff) == ["b.txt"]

    def test_plan_endpoint_reports_missing_binary(self, owner, monkeypatch):
        monkeypatch.setattr(settings, "runner_adapter", "grok")
        monkeypatch.setattr(settings, "grok_binary", "/definitely/not/grok")
        client = _client(owner[1])
        task_id = client.post("/api/tasks/", json={"prompt": "x"}).json()["id"]
        resp = client.post(f"/api/tasks/{task_id}/plan")
        assert resp.status_code == 503
        assert "GANTRY_GROK_BINARY" in resp.json()["detail"]
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "failed"


class TestDiffSafety:
    @pytest.mark.parametrize("path", ["../evil.txt", "/etc/passwd", ".git/config", "a/../../x"])
    def test_rejects_escaping_paths(self, path):
        diff = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n"
        with pytest.raises(InvalidDiffError):
            diff_paths(diff)

    def test_rejects_non_diff(self):
        with pytest.raises(InvalidDiffError):
            diff_paths("just some prose")
        with pytest.raises(InvalidDiffError):
            diff_paths("")

    def test_hunk_content_is_not_mistaken_for_headers(self):
        diff = make_file_diff("sql.txt", "keep\n-- drop me\n", "keep\n--- new\n")
        assert diff_paths(diff) == ["sql.txt"]

    def test_apply_refuses_path_outside_worktree_root(self, tmp_path):
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        with pytest.raises(RunnerError):
            apply_diff("p1", make_file_diff("a.txt", None, "x\n"), str(outside))

    def test_apply_refuses_traversal_diff(self):
        worktree = get_or_create_worktree("task-trav")
        diff = "--- /dev/null\n+++ b/../escape.txt\n@@ -0,0 +1 @@\n+x\n"
        with pytest.raises(InvalidDiffError):
            apply_diff("p2", diff, str(worktree))
        assert not (worktree.parent / "escape.txt").exists()


class TestTaskStore:
    def test_persists_to_json_and_reloads(self, tmp_path):
        path = tmp_path / "tasks.json"
        store = TaskStore(path)
        task = store.create("do it", created_by=7)
        store.update(task.id, status="planned", preview_id="p1", plan_summary="s")
        reloaded = TaskStore(path)
        got = reloaded.get(task.id)
        assert (got.prompt, got.created_by, got.status, got.preview_id) == ("do it", 7, "planned", "p1")
        reloaded.clear()
        assert TaskStore(path)._tasks == {}


class TestRemoteServices:
    def test_runner_and_apply_proxy(self, owner, monkeypatch):
        calls = []
        from backend.services.runner import service as svc_mod
        from backend.services.preview_store import content_hash as hash_payload

        def fake_post(url, body, *, token):
            assert token
            calls.append(url)
            if url.endswith("/internal/ensure_worktree"):
                path = get_or_create_worktree(body["task_id"])
                return {"task_id": body["task_id"], "worktree_path": str(path)}
            if url.endswith("/internal/plan"):
                return {
                    "diff": make_file_diff("remote.txt", None, "r\n"),
                    "steps": ["s"],
                    "summary": "remote",
                    "adapter": "mock",
                }
            payload = body["payload"]
            assert hash_payload(payload) == body["content_hash"]
            from backend.services.runner.plan_patch import read_plan_diff

            raw = read_plan_diff(payload["task_id"])
            return svc_mod.apply_diff(
                body["preview_id"], raw, payload["worktree_path"]
            ).to_dict()

        runner_tok = "r" * 32
        apply_tok = "a" * 32
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", runner_tok)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", apply_tok)
        monkeypatch.setattr(settings, "runner_url", "http://gantry-runner:8001")
        monkeypatch.setattr(settings, "apply_url", "http://gantry-apply:8002")
        monkeypatch.setattr(svc_mod, "_post_remote", fake_post)
        client = _client(owner[1])
        _, data = _plan(client)
        assert _approve(client, data["preview"]).status_code == 200
        assert calls == [
            "http://gantry-apply:8002/internal/ensure_worktree",
            "http://gantry-runner:8001/internal/plan",
            "http://gantry-apply:8002/internal/apply",
        ]
        assert (Path(data["preview"]["payload"]["worktree_path"]) / "remote.txt").read_text() == "r\n"

    def test_runner_app_plan_and_token(self, monkeypatch):
        from backend import runner_app

        runner_tok = "r" * 32
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", runner_tok)
        monkeypatch.delenv("GANTRY_APPLY_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_ENV", "dev")
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        client = TestClient(runner_app.app)
        worktree = get_or_create_worktree("task-r1")
        body = {"task_id": "task-r1", "prompt": "hi", "worktree_path": str(worktree)}
        health = client.get("/health").json()
        assert health["service"] == "gantry-runner"
        assert health["mock_adapter"] is True
        assert health["warning"] == "MOCK_ADAPTER_ACTIVE"
        assert client.post("/internal/plan", json=body).status_code == 401
        resp = client.post(
            "/internal/plan",
            json=body,
            headers={"X-Gantry-Internal-Token": runner_tok},
        )
        assert resp.status_code == 200
        assert MOCK_FILENAME in resp.json()["diff"]
        assert not (worktree / MOCK_FILENAME).exists()
        bad = dict(body, worktree_path="/tmp")
        assert client.post(
            "/internal/plan",
            json=bad,
            headers={"X-Gantry-Internal-Token": runner_tok},
        ).status_code == 400

    def test_apply_app_applies_once_and_validates_hash(self, monkeypatch):
        from backend import apply_app
        from backend.services.preview_store import content_hash as hash_payload

        apply_tok = "a" * 32
        monkeypatch.delenv("GANTRY_RUNNER_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", apply_tok)
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        client = TestClient(apply_app.app)
        worktree = get_or_create_worktree("task-a1")
        diff = make_file_diff(MOCK_FILENAME, None, "z\n")
        from backend.services.runner.plan_patch import raw_diff_sha256, write_plan_diff

        write_plan_diff("task-a1", diff)
        payload = {
            "task_id": "task-a1",
            "diff": diff,
            "raw_diff_sha256": raw_diff_sha256(diff),
            "plan": {"steps": [], "summary": "", "adapter": "mock"},
            "worktree_path": str(worktree),
        }
        body = {
            "preview_id": "prev-a1",
            "content_hash": hash_payload(payload),
            "payload": payload,
        }
        headers = {"X-Gantry-Internal-Token": apply_tok}
        assert client.get("/health").json()["service"] == "gantry-apply"
        assert client.post("/internal/apply", json=body).status_code == 401
        first = client.post("/internal/apply", json=body, headers=headers).json()
        second = client.post("/internal/apply", json=body, headers=headers).json()
        assert first["applied"] is True and second["applied"] is False and second["already_applied"] is True
        assert (worktree / MOCK_FILENAME).read_text() == "z\n"
        mismatched = dict(body, content_hash="0" * 64)
        assert client.post("/internal/apply", json=mismatched, headers=headers).status_code == 422
        write_plan_diff("task-a1", make_file_diff(MOCK_FILENAME, None, "q\n"))
        bad_payload = dict(payload, diff=make_file_diff(MOCK_FILENAME, None, "q\n"))
        bad = {
            "preview_id": "prev-a2",
            "content_hash": hash_payload(bad_payload),
            "payload": bad_payload,
        }
        assert client.post("/internal/apply", json=bad, headers=headers).status_code == 422
