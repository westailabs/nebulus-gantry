"""Round 5 regressions (R4-1 token_pair stdlib, pending audit, MCP, ollama-init)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
import yaml  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.models.audit_event import AuditEvent  # noqa: E402
from backend.services.audit_service import (  # noqa: E402
    abandon_stale_pending_apply_results,
    append_apply_outcome,
    ensure_pending_apply_result,
    find_pending_apply_result,
)
from backend.services.token_pair import (  # noqa: E402
    MissingInternalTokenError,
    validate_token_pair,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestTokenPairStdlibR41:
    def test_token_pair_module_has_no_fastapi_import(self):
        text = (REPO_ROOT / "backend" / "services" / "token_pair.py").read_text()
        for line in text.splitlines():
            stripped = line.strip()
            assert not stripped.startswith("import fastapi")
            assert not stripped.startswith("from fastapi")
        start = (REPO_ROOT / "scripts" / "gantry_start.py").read_text()
        assert "from backend.services.token_pair import" in start
        assert "from backend.services.runner.internal_auth" not in start
        assert "sys.path.insert" in start

    def test_validate_rules(self, monkeypatch):
        monkeypatch.delenv("GANTRY_INTERNAL_TOKEN", raising=False)
        monkeypatch.setenv("GANTRY_RUNNER_TOKEN", "r" * 32)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "a" * 32)
        assert validate_token_pair() == ("r" * 32, "a" * 32)
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "r" * 32)
        with pytest.raises(MissingInternalTokenError, match="different"):
            validate_token_pair()
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "short")
        with pytest.raises(MissingInternalTokenError, match="at least"):
            validate_token_pair()
        monkeypatch.setenv("GANTRY_APPLY_TOKEN", "a" * 32)
        monkeypatch.setenv("GANTRY_INTERNAL_TOKEN", "legacy" * 8)
        with pytest.raises(MissingInternalTokenError, match="no longer accepted"):
            validate_token_pair()

    def test_gantry_start_works_without_fastapi(self, tmp_path):
        """Wrapper must get past import and fail only on token rules (R4-1)."""
        block = tmp_path / "block_fastapi"
        block.mkdir()
        (block / "fastapi.py").write_text(
            "raise ImportError('fastapi blocked for R4-1 test')\n"
        )
        env = os.environ.copy()
        # Put the blocker first so `import fastapi` fails; repo root second
        # so backend.services.token_pair still resolves.
        env["PYTHONPATH"] = os.pathsep.join(
            [str(block), str(REPO_ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
        )
        for key in ("GANTRY_INTERNAL_TOKEN", "GANTRY_RUNNER_TOKEN", "GANTRY_APPLY_TOKEN"):
            env.pop(key, None)

        probe = subprocess.run(
            [sys.executable, "-c", "import fastapi"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert probe.returncode != 0

        # Blank tokens: import succeeds, validation fails with rc 2 (not UnboundLocalError).
        start = REPO_ROOT / "scripts" / "gantry_start.py"
        blank = subprocess.run(
            [sys.executable, str(start), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert blank.returncode == 2, blank.stdout + blank.stderr
        assert "UnboundLocalError" not in blank.stderr
        assert "error:" in blank.stderr

        # Distinct long tokens: import + validation succeed; compose may fail later.
        env["GANTRY_RUNNER_TOKEN"] = "r" * 32
        env["GANTRY_APPLY_TOKEN"] = "a" * 32
        # Stub docker so we never start containers after a successful token check.
        from backend.tests.gantry_start_fake_docker import FAKE_DOCKER

        fake_docker = tmp_path / "docker"
        fake_docker.write_text(FAKE_DOCKER)
        fake_docker.chmod(0o755)
        env["PATH"] = f"{tmp_path}{os.pathsep}" + env.get("PATH", "")
        volume = tmp_path / "gantry-data-volume"
        volume.mkdir()
        env["GANTRY_FAKE_VOLUME_MOUNT"] = str(volume)
        env["GANTRY_DATA_VOLUME"] = "gantry-data"
        ok = subprocess.run(
            [sys.executable, str(start), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert ok.returncode == 0, ok.stdout + ok.stderr
        assert "UnboundLocalError" not in ok.stderr


class TestPendingAuditR42R43:
    @pytest.fixture
    def db(self):
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        maker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        Base.metadata.create_all(bind=engine)
        session = maker()
        try:
            yield session
        finally:
            session.close()
            Base.metadata.drop_all(bind=engine)
            engine.dispose()

    def test_ensure_reuses_pending_and_appends_outcome(self, db):
        first = ensure_pending_apply_result(
            db, detail={"preview_id": "p1", "task_id": "t1", "outcome": "pending"}
        )
        second = ensure_pending_apply_result(
            db, detail={"preview_id": "p1", "task_id": "t1", "outcome": "pending"}
        )
        assert first.id == second.id
        assert db.query(AuditEvent).filter_by(action="runner.apply_result").count() == 1
        assert append_apply_outcome(
            db, first, detail={"outcome": "applied", "post_hash": "abc"}
        )
        rows = db.query(AuditEvent).filter_by(action="runner.apply_result").all()
        assert len(rows) == 2
        pending = next(r for r in rows if r.id == first.id)
        assert json.loads(pending.detail)["outcome"] == "pending"
        final = next(r for r in rows if r.id != first.id)
        detail = json.loads(final.detail)
        assert detail["outcome"] == "applied"
        assert detail["pending_id"] == first.id
        assert find_pending_apply_result(db, "p1") is None

    def test_abandon_stale_pending(self, db):
        pending = ensure_pending_apply_result(
            db, detail={"preview_id": "orphan", "outcome": "pending"}
        )
        n = abandon_stale_pending_apply_results(db, older_than_seconds=0)
        assert n == 1
        db.expire_all()
        still = db.query(AuditEvent).filter_by(id=pending.id).one()
        assert json.loads(still.detail)["outcome"] == "pending"
        abandoned = [
            r for r in db.query(AuditEvent).filter_by(action="runner.apply_result").all()
            if json.loads(r.detail).get("outcome") == "abandoned"
        ]
        assert len(abandoned) == 1
        assert json.loads(abandoned[0].detail)["pending_id"] == pending.id
        assert "abandoned_at" in json.loads(abandoned[0].detail)

    def test_abandon_respects_age(self, db):
        row = ensure_pending_apply_result(
            db, detail={"preview_id": "fresh", "outcome": "pending"}
        )
        row.timestamp = datetime.now(timezone.utc) - timedelta(seconds=10)
        db.add(row)
        db.commit()
        assert abandon_stale_pending_apply_results(db, older_than_seconds=3600) == 0
        assert find_pending_apply_result(db, "fresh") is not None
        assert abandon_stale_pending_apply_results(db, older_than_seconds=5) == 1


class TestMcpLookoutR42:
    @pytest.mark.parametrize(
        "args",
        [
            {"note": "\uff5e/.ssh/id_rsa"},  # fullwidth tilde
            {"note": "\u02dc/secret"},  # small tilde
            {"note": "\u2053/secret"},  # swung dash
            {"note": "\u223d/secret"},  # reversed tilde
            {"note": "\u301c/secret"},  # wave dash (already listed; keep)
            {"meta": "%2e%2e"},
            {"meta": "%2E%2E"},
            {"meta": "%2fetc%2fpasswd"},
            {"meta": "%2Ftmp"},
            {"meta": "%7e/secret"},
        ],
    )
    def test_unknown_key_tilde_and_encoded_rejected(self, args, tmp_path, monkeypatch):
        from backend.config import settings
        from backend.routers.mcp import assert_mcp_read_path_safe

        monkeypatch.setattr(settings, "mcp_read_roots", [str(tmp_path)])
        with pytest.raises(ValueError):
            assert_mcp_read_path_safe(args)

    def test_plain_non_path_still_allowed(self, tmp_path, monkeypatch):
        from backend.config import settings
        from backend.routers.mcp import assert_mcp_read_path_safe

        monkeypatch.setattr(settings, "mcp_read_roots", [str(tmp_path)])
        assert_mcp_read_path_safe({"query": "plain-text-not-a-path", "limit": "5"})


class TestOllamaInitHardeningR41:
    def test_ollama_init_drops_caps_readonly(self):
        data = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
        init = data["services"]["ollama-init"]
        assert init.get("read_only") is True
        assert init.get("cap_drop") == ["ALL"]
        assert set(init.get("cap_add") or []) >= {"CHOWN", "DAC_OVERRIDE", "FOWNER"}
        assert "no-new-privileges:true" in (init.get("security_opt") or [])
