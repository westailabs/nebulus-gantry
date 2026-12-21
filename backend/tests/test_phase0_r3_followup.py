"""Round 3 follow-up regressions on PR #17 head 0809fd9.

R3-1: execute/proposal must hash the frozen payload (incl. gated fields).
T1: preview create freezes parsed project when caller omits active_project.
T3/R3-3: CLI wildcards, tilde workdirs, --resume denylist, NFKC/zero-width.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

# Prefer a sibling / mounted nebulus-atom so tests use the real TaskParser.
_ATOM_CANDIDATES = (
    Path(__file__).resolve().parents[2].parent / "nebulus-atom",
    Path("/agent/repos/nebulus-atom"),
    Path("/atom"),
    Path("/tmp/nebulus-atom"),
)
for _cand in _ATOM_CANDIDATES:
    if (_cand / "nebulus_swarm" / "overlord" / "task_parser.py").is_file():
        _atom = str(_cand)
        if _atom not in sys.path:
            sys.path.insert(0, _atom)
        break

from backend.schemas.dispatch import DispatchContext, DispatchRequest  # noqa: E402
from backend.services.cli_command_builder import (  # noqa: E402
    CliFlagPolicyError,
    SandboxContext,
    build_cli_command,
)
from backend.services.conversation_router import ConversationRouter  # noqa: E402
from backend.services.preview_store import (  # noqa: E402
    PreviewHashMismatch,
    get_preview_store,
    reset_preview_store,
)


def _require_nebulus_atom() -> None:
    """Skip only real-parser tests locally; fail hard in CI if atom missing."""
    import importlib

    try:
        importlib.import_module("nebulus_swarm.overlord.task_parser")
    except ImportError:
        if os.environ.get("REQUIRE_NEBULUS_ATOM") or os.environ.get(
            "GITHUB_ACTIONS"
        ):
            pytest.fail(
                "nebulus-atom required in CI for unmocked Overlord parser tests "
                "(REQUIRE_NEBULUS_ATOM / GITHUB_ACTIONS set)"
            )
        pytest.skip(
            "nebulus-atom not importable; skipping unmocked Overlord parser test"
        )


@pytest.fixture(autouse=True)
def _reset_previews():
    reset_preview_store()
    yield
    reset_preview_store()


def _real_parser_service(tmp_path: Path):
    """OverlordService wired with the real nebulus_swarm TaskParser (no mock)."""
    _require_nebulus_atom()
    from nebulus_swarm.overlord.dispatch import DispatchResult
    from nebulus_swarm.overlord.graph import DependencyGraph
    from nebulus_swarm.overlord.proposal_manager import (
        Proposal,
        ProposalState,
        ProposalStore,
    )
    from nebulus_swarm.overlord.registry import OverlordConfig, ProjectConfig
    from nebulus_swarm.overlord.task_parser import TaskParser

    from backend.services.overlord_service import OverlordService

    proj_path = tmp_path / "nebulus-core"
    proj_path.mkdir()
    cfg = OverlordConfig(
        projects={
            "nebulus-core": ProjectConfig(
                name="nebulus-core",
                path=proj_path,
                remote="",
                role="shared-library",
            )
        }
    )
    graph = DependencyGraph(cfg)
    parser = TaskParser(graph)
    assert type(parser).__module__.startswith("nebulus_swarm")
    assert type(parser).__name__ == "TaskParser"

    svc = OverlordService.__new__(OverlordService)
    svc._config = cfg
    svc._graph = graph
    svc._task_parser = parser
    svc._dispatch = MagicMock()
    svc._dispatch.execute.return_value = DispatchResult(
        status="success", steps=[], reason="ok"
    )
    svc._proposal_store = ProposalStore(str(tmp_path / "proposals.db"))
    return svc, Proposal, ProposalState


async def _collect(agen):
    return [event async for event in agen]


# ── R3-1: frozen payload hash on execute + proposal ─────────────────────────


class TestR31FrozenPayloadHash:
    def test_r31_create_approve_execute_with_real_parser(self, tmp_path):
        """Unmocked create → approve → execute must not PreviewHashMismatch."""
        svc, _, _ = _real_parser_service(tmp_path)
        created = svc.create_dispatch_preview(
            "run tests in nebulus-core",
            created_by=1,
            created_by_role="admin",
            active_project="nebulus-core",
            token_budget=12000,
        )
        assert "active_project" in created["payload"]
        assert created["payload"]["token_budget"] == 12000

        store = get_preview_store()
        store.approve(
            created["preview_id"],
            actor_id=1,
            actor_role="admin",
            expected_hash=created["content_hash"],
        )

        # On 0809fd9 this raises PreviewHashMismatch after consuming the preview.
        result = svc.execute_preview(
            created["preview_id"],
            actor_id=1,
            actor_role="admin",
            content_hash=created["content_hash"],
        )
        assert result["status"] == "success"
        assert store.get(created["preview_id"]).state == "consumed"
        svc._dispatch.execute.assert_called_once()
        plan = svc._dispatch.execute.call_args[0][0]
        assert plan.task == "run tests in nebulus-core"
        assert plan.scope.projects == ["nebulus-core"]

    def test_r31_proposal_approve_path_with_real_parser(self, tmp_path):
        svc, Proposal, ProposalState = _real_parser_service(tmp_path)
        prop = Proposal(
            id="prop-r31",
            task="run tests in nebulus-core",
            scope_projects=["nebulus-core"],
            scope_impact="low",
            affects_remote=False,
            reason="follow-up",
            state=ProposalState.PENDING,
        )
        svc._proposal_store.save(prop)

        preview = svc.create_proposal_preview(
            "prop-r31", created_by=1, created_by_role="admin"
        )
        store = get_preview_store()
        store.approve(
            preview["preview_id"],
            actor_id=1,
            actor_role="admin",
            expected_hash=preview["content_hash"],
        )

        out = svc.approve_proposal(
            "prop-r31",
            preview["preview_id"],
            actor_id=1,
            actor_role="admin",
            content_hash=preview["content_hash"],
        )
        assert out["message"] == "Proposal approved and executed"
        assert out["result"]["status"] == "success"
        assert store.get(preview["preview_id"]).state == "consumed"

    def test_r31_execute_does_not_rehash_reparsed_plan(self, tmp_path):
        """Regression: re-parse hash omitted gated fields → mismatch on 0809fd9."""
        svc, _, _ = _real_parser_service(tmp_path)
        created = svc.create_dispatch_preview(
            "run tests in nebulus-core",
            created_by=1,
            created_by_role="admin",
            token_budget=50000,
        )
        store = get_preview_store()
        store.approve(
            created["preview_id"], actor_id=1, actor_role="admin"
        )
        # Must succeed: execute uses frozen payload, not a rebuilt plan hash.
        try:
            svc.execute_preview(
                created["preview_id"],
                actor_id=1,
                actor_role="admin",
                content_hash=created["content_hash"],
            )
        except PreviewHashMismatch as exc:
            pytest.fail(f"frozen execute raised PreviewHashMismatch: {exc}")


# ── T1: freeze parsed project at create ─────────────────────────────────────


class TestT1FreezeParsedProject:
    def test_t1_create_from_task_only_freezes_project(self, tmp_path):
        svc, _, _ = _real_parser_service(tmp_path)
        created = svc.create_dispatch_preview(
            "run tests in nebulus-core",
            created_by=7,
            created_by_role="user",
            # UI / proposal style: no active_project supplied
        )
        assert created["payload"]["active_project"] == "nebulus-core"

    @pytest.mark.asyncio
    async def test_t1_chat_dispatch_sees_frozen_project(self, tmp_path):
        svc, _, _ = _real_parser_service(tmp_path)
        created = svc.create_dispatch_preview(
            "run tests in nebulus-core",
            created_by=7,
            created_by_role="user",
        )
        store = get_preview_store()
        store.approve(
            created["preview_id"], actor_id=7, actor_role="user"
        )

        actor = MagicMock()
        actor.id = 7
        actor.role = "user"

        router = ConversationRouter()
        request = DispatchRequest(
            user_message="run tests in nebulus-core",
            preview_id=created["preview_id"],
            content_hash=created["content_hash"],
            context=DispatchContext(active_project=None),
        )

        mock_gov = MagicMock()
        mock_gov.run_governance_check.return_value = {
            "approved": True,
            "violations": [],
        }
        mock_gov.dispatch_from_chat.return_value = {
            "status": "completed",
            "task_id": "t-t1",
            "reason": "ok",
        }
        with patch(
            "backend.services.overlord_service.get_overlord_service",
            return_value=mock_gov,
        ):
            events = await _collect(router.route_message(request, actor=actor))

        mock_gov.run_governance_check.assert_called_once_with(
            "run tests in nebulus-core", "nebulus-core"
        )
        assert any(e.type == "result" for e in events)


# ── T3 / R3-3: CLI leftovers ─────────────────────────────────────────────────


class TestT3CliLeftovers:
    def test_t3_available_tools_star_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--available-tools=*"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--available-tools", "*"]
            )

    def test_t3_available_tools_all_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--available-tools=all"]
            )

    def test_t3_available_tools_wildcard_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--available-tools=read,*"],
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                extra_args=["--available-tools=shell?"],
            )

    def test_t3_workdir_tilde_rejected(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--workdir=~"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--workdir", "~/x"]
            )

    def test_t3_workdir_expanduser_realpath_outside_mount(self, tmp_path):
        allowed = tmp_path / "proj"
        allowed.mkdir()
        sandbox = SandboxContext(
            sandboxed_worktree=True,
            has_write_credentials=False,
            allowed_mounts=(str(allowed),),
            worktree_path=str(allowed),
        )
        # Symlink that expands outside the mount after realpath.
        outside = tmp_path / "outside"
        outside.mkdir()
        link = allowed / "escape"
        link.symlink_to(outside)
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot",
                "plan",
                "x",
                sandbox=sandbox,
                extra_args=["--workdir", str(link)],
            )

    def test_t3_resume_rejected_unless_allowlisted(self):
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--resume"]
            )
        with pytest.raises(CliFlagPolicyError):
            build_cli_command(
                "copilot", "plan", "x", extra_args=["--resume=session"]
            )

    def test_t3_nfkc_and_zero_width_normalize_false(self):
        # NFKC maps fullwidth LATIN to ASCII; strip zero-width before checks.
        fullwidth_false = "\uff46\uff41\uff4c\uff53\uff45"  # ｆａｌｓｅ
        zw_false = "f\u200bal\u200cse"
        for value in (fullwidth_false, zw_false):
            with pytest.raises(CliFlagPolicyError):
                build_cli_command(
                    "copilot",
                    "plan",
                    "x",
                    extra_args=[f"--sandbox={value}"],
                )

    def test_t3_nfkc_and_zero_width_normalize_shell(self):
        fullwidth_shell = "\uff53\uff48\uff45\uff4c\uff4c"  # ｓｈｅｌｌ
        zw_shell = "sh\u200bell"
        for value in (fullwidth_shell, zw_shell):
            with pytest.raises(CliFlagPolicyError):
                build_cli_command(
                    "copilot",
                    "plan",
                    "x",
                    extra_args=[f"--available-tools={value}"],
                )
