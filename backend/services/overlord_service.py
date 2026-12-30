"""Facade wrapping all Overlord module imports.

Provides graceful degradation if nebulus-atom is not on PYTHONPATH
or overlord.yml is missing.
"""
from __future__ import annotations

import logging
import math
from dataclasses import asdict
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ── Lazy import guard ────────────────────────────────────────────────────────

_OVERLORD_AVAILABLE = False
_IMPORT_ERROR: str | None = None

try:
    from nebulus_swarm.overlord.registry import (
        OverlordConfig,
        load_config,
    )
    from nebulus_swarm.overlord.scanner import scan_ecosystem, scan_project
    from nebulus_swarm.overlord.graph import DependencyGraph
    from nebulus_swarm.overlord.memory import OverlordMemory
    from nebulus_swarm.overlord.autonomy import AutonomyEngine, get_autonomy_summary
    from nebulus_swarm.overlord.dispatch import DispatchEngine, DispatchPlan
    from nebulus_swarm.overlord.model_router import ModelRouter
    from nebulus_swarm.overlord.task_parser import TaskParser
    from nebulus_swarm.overlord.proposal_manager import ProposalStore, ProposalState
    from nebulus_swarm.overlord.detectors import DetectionEngine

    _OVERLORD_AVAILABLE = True
except ImportError as exc:
    _IMPORT_ERROR = str(exc)
    logger.warning("Overlord modules not available: %s", exc)

# Daemon import is optional (requires slack_bolt which is heavy)
_OverlordDaemon = None
try:
    from nebulus_swarm.overlord.overlord_daemon import OverlordDaemon as _OverlordDaemon
except ImportError:
    logger.info("OverlordDaemon not available (slack_bolt not installed)")


# ── Service ──────────────────────────────────────────────────────────────────


class OverlordService:
    """Facade for all Overlord operations.

    Instantiates the required Overlord objects from ``~/.atom/overlord.yml``.
    All public methods return plain dicts suitable for JSON serialisation.
    """

    def __init__(self, config_path: Path | None = None) -> None:
        if not _OVERLORD_AVAILABLE:
            raise RuntimeError(
                f"Overlord modules not available: {_IMPORT_ERROR}"
            )

        self._config_path = config_path or Path.home() / ".atom" / "overlord.yml"
        if not self._config_path.exists():
            raise FileNotFoundError(
                f"Overlord config not found at {self._config_path}"
            )

        self._config: OverlordConfig = load_config(self._config_path)
        self._graph = DependencyGraph(self._config)
        self._memory = OverlordMemory()
        self._autonomy = AutonomyEngine(self._config)
        self._model_router = ModelRouter(self._config)
        self._dispatch = DispatchEngine(
            self._config, self._autonomy, self._graph, self._model_router
        )
        self._task_parser = TaskParser(self._graph)

        # Proposal store (sqlite in ~/.atom/overlord/)
        proposals_db = Path.home() / ".atom" / "overlord" / "proposals.db"
        self._proposal_store = ProposalStore(str(proposals_db))

        self._detection_engine = DetectionEngine(
            self._config, self._graph, self._autonomy
        )

    # ── Tier 1: Dashboard ────────────────────────────────────────────────

    def get_dashboard(self) -> dict[str, Any]:
        """Scan all projects and return dashboard data."""
        statuses = scan_ecosystem(self._config)
        projects = []
        for s in statuses:
            projects.append({
                "name": s.name,
                "role": s.config.role if s.config else "",
                "git": asdict(s.git),
                "tests": asdict(s.tests),
                "issues": s.issues,
            })

        # Daemon status
        daemon_info = {"running": False, "pid": None}
        if _OverlordDaemon is not None:
            try:
                pid = _OverlordDaemon.read_pid()
                if pid is not None:
                    daemon_info = {
                        "running": _OverlordDaemon.check_running(pid),
                        "pid": pid,
                    }
            except Exception:
                pass

        # Config summary
        autonomy_levels = get_autonomy_summary(self._config)
        scheduled_tasks: list[dict[str, object]] = []
        for task in self._config.schedule.tasks:
            scheduled_tasks.append({
                "name": task.name,
                "cron": task.cron,
                "enabled": task.enabled,
            })

        return {
            "projects": projects,
            "daemon": daemon_info,
            "config": {
                "autonomy_levels": autonomy_levels,
                "scheduled_tasks": scheduled_tasks,
            },
        }

    def scan_single_project(self, project_name: str) -> dict[str, Any]:
        """Scan a single project by name."""
        if project_name not in self._config.projects:
            raise KeyError(f"Unknown project: {project_name}")

        status = scan_project(self._config.projects[project_name])
        return {
            "name": status.name,
            "role": status.config.role if status.config else "",
            "git": asdict(status.git),
            "tests": asdict(status.tests),
            "issues": status.issues,
        }

    def get_graph(self) -> dict[str, Any]:
        """Return dependency graph as adjacency list + ASCII render."""
        adjacency: dict[str, list[str]] = {}
        for name in self._config.projects:
            adjacency[name] = self._graph.get_downstream(name)

        return {
            "adjacency": adjacency,
            "ascii": self._graph.render_ascii(),
        }

    # ── Tier 2: Memory ───────────────────────────────────────────────────

    def list_memory(
        self,
        query: str | None = None,
        category: str | None = None,
        project: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """List or search memory entries."""
        if query:
            entries = self._memory.search(
                query=query, category=category, project=project, limit=limit
            )
        else:
            entries = self._memory.get_recent(limit=limit)
            # Apply filters manually for get_recent
            if category:
                entries = [e for e in entries if e.category == category]
            if project:
                entries = [e for e in entries if e.project == project]

        result = [asdict(e) for e in entries]
        return {"entries": result, "count": len(result)}

    def add_memory(
        self, category: str, content: str, project: str | None = None
    ) -> str:
        """Add a memory entry. Returns the new entry ID."""
        return self._memory.remember(
            category=category, content=content, project=project
        )

    def delete_memory(self, entry_id: str) -> bool:
        """Delete a memory entry. Returns True if deleted."""
        return self._memory.forget(entry_id)

    # ── Tier 3: Dispatch ─────────────────────────────────────────────────

    def parse_task(self, task: str) -> dict[str, Any]:
        """Parse a natural-language task into a dispatch plan."""
        plan: DispatchPlan = self._task_parser.parse(task)
        return self._plan_to_dict(plan)

    @staticmethod
    def _plan_to_dict(plan: DispatchPlan) -> dict[str, Any]:
        return {
            "task": plan.task,
            "steps": [asdict(s) for s in plan.steps],
            "scope": asdict(plan.scope),
            "estimated_duration": plan.estimated_duration,
            "requires_approval": plan.requires_approval,
        }

    @staticmethod
    def _validate_frozen_dispatch_payload(payload: dict[str, Any]) -> None:
        """Reject malformed frozen steps/scope before consume (no KeyError).

        Raises :class:`PreviewError` so routers map to HTTP 400 and the
        preview stays unconsumed.
        """
        from backend.services.preview_store import PreviewError

        if not isinstance(payload, dict):
            raise PreviewError("Frozen dispatch payload must be an object")
        if not payload.get("task"):
            raise PreviewError("Frozen dispatch payload missing task")
        steps = payload.get("steps")
        if steps is None:
            raise PreviewError("Frozen dispatch payload missing steps")
        if not isinstance(steps, list):
            raise PreviewError("Frozen dispatch payload steps must be a list")
        seen_ids: set[str] = set()
        for i, step in enumerate(steps):
            OverlordService._validate_frozen_step(i, step, seen_ids)
        for i, step in enumerate(steps):
            for dep in step.get("dependencies") or []:
                if dep not in seen_ids:
                    raise PreviewError(
                        f"Frozen dispatch step[{i}] depends on unknown step id {dep!r}"
                    )
                if dep == step["id"]:
                    raise PreviewError(
                        f"Frozen dispatch step[{i}] cannot depend on itself"
                    )
        OverlordService._check_acyclic(steps)
        OverlordService._check_number_or_null(
            payload.get("estimated_duration"), "estimated_duration"
        )
        scope = payload.get("scope")
        if scope is not None and not isinstance(scope, dict):
            raise PreviewError("Frozen dispatch payload scope must be an object")
        projects = (scope or {}).get("projects")
        if projects is not None and (
            not isinstance(projects, list)
            or any(not isinstance(p, str) or not p.strip() for p in projects)
        ):
            raise PreviewError(
                "Frozen dispatch scope.projects must be a list of non-empty strings"
            )

    @staticmethod
    def _validate_frozen_step(
        i: int, step: Any, seen_ids: set[str]
    ) -> None:
        """Type and shape checks for one frozen step; records its id in ``seen_ids``."""
        from backend.services.preview_store import PreviewError

        if not isinstance(step, dict):
            raise PreviewError(f"Frozen dispatch step[{i}] must be an object")
        for key in ("id", "action", "project"):
            value = step.get(key)
            if value is None or value == "":
                raise PreviewError(
                    f"Frozen dispatch step[{i}] missing required fields: {key}"
                )
            if not isinstance(value, str) or not value.strip():
                raise PreviewError(
                    f"Frozen dispatch step[{i}] {key} must be a non-empty string"
                )
        if step["id"] in seen_ids:
            raise PreviewError(
                f"Frozen dispatch step[{i}] has duplicate id {step['id']!r}"
            )
        seen_ids.add(step["id"])
        OverlordService._check_number_or_null(
            step.get("timeout"), f"step[{i}] timeout"
        )
        OverlordService._check_number_or_null(
            step.get("estimated_duration"), f"step[{i}] estimated_duration"
        )
        deps = step.get("dependencies")
        if deps is not None and (
            not isinstance(deps, list) or any(not isinstance(d, str) for d in deps)
        ):
            raise PreviewError(
                f"Frozen dispatch step[{i}] dependencies must be a list of strings"
            )
        model_tier = step.get("model_tier")
        if model_tier is not None and not isinstance(model_tier, str):
            raise PreviewError(
                f"Frozen dispatch step[{i}] model_tier must be a string or null"
            )

    @staticmethod
    def _check_number_or_null(value: Any, label: str) -> None:
        from backend.services.preview_store import PreviewError

        if value is None:
            return
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise PreviewError(
                f"Frozen dispatch {label} must be a non-negative number or null"
            )

    @staticmethod
    def _check_acyclic(steps: list[dict[str, Any]]) -> None:
        from backend.services.preview_store import PreviewError

        remaining = {s["id"]: set(s.get("dependencies") or []) for s in steps}
        while remaining:
            ready = [sid for sid, deps in remaining.items() if not deps]
            if not ready:
                raise PreviewError(
                    "Frozen dispatch steps contain a dependency cycle"
                )
            for sid in ready:
                del remaining[sid]
            for deps in remaining.values():
                deps.difference_update(ready)

    @staticmethod
    def _plan_from_frozen_payload(payload: dict[str, Any]) -> DispatchPlan:
        """Rebuild a DispatchPlan from the frozen preview payload only.

        Execute must never re-parse the task for hashing — gated fields
        (``active_project``, ``token_budget``) live on the payload and would
        not match a plan rebuilt from the task string alone.

        Callers must run :meth:`_validate_frozen_dispatch_payload` first so
        malformed steps fail before the preview is consumed.
        """
        from nebulus_swarm.overlord.action_scope import ActionScope
        from nebulus_swarm.overlord.dispatch import DispatchStep

        OverlordService._validate_frozen_dispatch_payload(payload)

        steps = [
            DispatchStep(
                id=str(s["id"]),
                action=str(s["action"]),
                project=str(s["project"]),
                dependencies=list(s.get("dependencies") or []),
                model_tier=s.get("model_tier"),
                timeout=int(s.get("timeout") or 300),
            )
            for s in (payload.get("steps") or [])
        ]
        scope_raw = payload.get("scope") or {}
        scope = ActionScope(
            projects=list(scope_raw.get("projects") or []),
            branches=list(scope_raw.get("branches") or []),
            destructive=bool(scope_raw.get("destructive", False)),
            reversible=bool(scope_raw.get("reversible", True)),
            affects_remote=bool(scope_raw.get("affects_remote", False)),
            estimated_impact=str(scope_raw.get("estimated_impact") or "low"),
        )
        return DispatchPlan(
            task=str(payload["task"]),
            steps=steps,
            scope=scope,
            estimated_duration=int(payload.get("estimated_duration") or 0),
            requires_approval=bool(payload.get("requires_approval", False)),
        )

    @staticmethod
    def _project_from_plan(plan: DispatchPlan) -> str | None:
        """First scoped project from a parsed plan (UI/proposal freeze source)."""
        projects = getattr(getattr(plan, "scope", None), "projects", None) or []
        if not projects:
            return None
        return str(projects[0])

    def create_dispatch_preview(
        self,
        task: str,
        *,
        created_by: int | None = None,
        created_by_role: str | None = None,
        proposal_id: str | None = None,
        active_project: str | None = None,
        token_budget: int | None = 50000,
    ) -> dict[str, Any]:
        """Parse once and freeze the plan as an action preview (state=created).

        ``active_project`` and ``token_budget`` are part of the frozen payload
        (and therefore the content hash). Execute uses only these values.
        When the caller omits ``active_project`` (UI / proposal create), the
        parsed plan's first scoped project is frozen so chat governance can
        resolve the project.
        """
        from backend.services.preview_store import get_preview_store

        plan = self._task_parser.parse(task)
        payload = self._plan_to_dict(plan)
        if active_project is None:
            active_project = self._project_from_plan(plan)
        payload["active_project"] = active_project
        payload["token_budget"] = (
            50000 if token_budget is None else int(token_budget)
        )
        meta: dict[str, Any] = {}
        if proposal_id:
            meta["proposal_id"] = proposal_id
        preview = get_preview_store().create(
            "overlord.dispatch",
            payload,
            created_by=created_by,
            created_by_role=created_by_role,
            metadata=meta,
        )
        return {
            "preview_id": preview.preview_id,
            "content_hash": preview.content_hash,
            "action_type": preview.action_type,
            "payload": preview.payload,
            "expires_at": preview.expires_at.isoformat(),
            "state": preview.state,
            "created_by": preview.created_by,
            "plan": {
                k: v
                for k, v in payload.items()
                if k not in ("active_project", "token_budget")
            },
        }

    def create_halt_preview(
        self,
        *,
        created_by: int | None = None,
        created_by_role: str | None = None,
        reason: str = "halt",
    ) -> dict[str, Any]:
        """Freeze a halt command as an action preview (state=created)."""
        from backend.services.preview_store import get_preview_store

        payload = {"command": "halt", "reason": reason}
        preview = get_preview_store().create(
            "overlord.halt",
            payload,
            created_by=created_by,
            created_by_role=created_by_role,
        )
        return {
            "preview_id": preview.preview_id,
            "content_hash": preview.content_hash,
            "action_type": preview.action_type,
            "payload": preview.payload,
            "expires_at": preview.expires_at.isoformat(),
            "state": preview.state,
            "created_by": preview.created_by,
        }

    def approve_preview(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        content_hash: str | None = None,
    ) -> dict[str, Any]:
        """Explicit approve step: created → approved."""
        from backend.services.preview_store import get_preview_store

        preview = get_preview_store().approve(
            preview_id,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_hash=content_hash,
        )
        return preview.to_dict()

    def execute_preview(
        self,
        preview_id: str,
        *,
        actor_id: int | None = None,
        actor_role: str | None = None,
        content_hash: str | None = None,
    ) -> dict[str, Any]:
        """Apply a frozen dispatch preview (must be approved; hash must match)."""
        from backend.services.preview_store import get_preview_store

        store = get_preview_store()
        # Validate structure *before* consume so a bad step fails closed
        # without burning the approved preview (HTTP 400 via PreviewError).
        pending = store.get(preview_id)
        self._validate_frozen_dispatch_payload(pending.payload)

        preview = store.consume(
            preview_id,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_action_type="overlord.dispatch",
            expected_hash=content_hash,
        )
        # Execute the frozen payload only — never re-parse the task for a
        # secondary hash. Consume already verified content_hash against the
        # stored payload (including active_project / token_budget).
        plan = self._plan_from_frozen_payload(preview.payload)
        result = self._dispatch.execute(plan, auto_approve=True)
        return {
            "status": result.status,
            "steps": [asdict(s) for s in result.steps],
            "reason": result.reason,
            "preview_id": preview_id,
            "content_hash": preview.content_hash,
        }

    def execute_halt_preview(
        self,
        preview_id: str,
        *,
        actor_id: int | None = None,
        actor_role: str | None = None,
        content_hash: str | None = None,
    ) -> dict[str, Any]:
        """Consume an approved halt preview and run halt_all."""
        from backend.services.preview_store import get_preview_store

        get_preview_store().consume(
            preview_id,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_action_type="overlord.halt",
            expected_hash=content_hash,
        )
        return self.halt_all()

    def execute_task(
        self, task: str, auto_approve: bool = False
    ) -> dict[str, Any]:
        """Ungated execute is disabled (Phase 0). Use :meth:`execute_preview`."""
        raise PermissionError(
            "Ungated execute_task is disabled; create a dispatch preview "
            "and call execute_preview(preview_id)"
        )

    def list_proposals(self, state: str | None = None) -> list[dict[str, Any]]:
        """List proposals, optionally filtered by state."""
        if state == "pending":
            proposals = self._proposal_store.list_pending()
        else:
            proposals = self._proposal_store.list_all()

        if state and state != "pending":
            proposals = [
                p for p in proposals if p.state.value == state
            ]

        return [
            {
                "id": p.id,
                "task": p.task,
                "scope_projects": p.scope_projects,
                "scope_impact": p.scope_impact,
                "affects_remote": p.affects_remote,
                "reason": p.reason,
                "state": p.state.value if hasattr(p.state, "value") else str(p.state),
                "created_at": p.created_at,
                "resolved_at": p.resolved_at,
                "result_summary": p.result_summary,
            }
            for p in proposals
        ]

    def create_proposal_preview(
        self,
        proposal_id: str,
        *,
        created_by: int | None = None,
        created_by_role: str | None = None,
    ) -> dict[str, Any]:
        """Freeze the current proposal task as a dispatch preview."""
        proposal = self._proposal_store.get(proposal_id)
        if not proposal:
            raise KeyError(f"Proposal not found: {proposal_id}")
        return self.create_dispatch_preview(
            proposal.task,
            created_by=created_by,
            created_by_role=created_by_role,
            proposal_id=proposal_id,
        )

    def approve_proposal(
        self,
        proposal_id: str,
        preview_id: str,
        *,
        actor_id: int | None = None,
        actor_role: str | None = None,
        content_hash: str | None = None,
    ) -> dict[str, Any]:
        """Approve a proposal by applying its frozen preview (no re-parse of live text)."""
        from backend.services.preview_store import get_preview_store

        proposal = self._proposal_store.get(proposal_id)
        if not proposal:
            raise KeyError(f"Proposal not found: {proposal_id}")

        stored = get_preview_store().get(preview_id)
        if stored.metadata.get("proposal_id") != proposal_id:
            raise ValueError(
                "Preview is not bound to this proposal; create a proposal preview first"
            )

        # Require a separate explicit approve step — never auto-approve here.
        if stored.state != "approved":
            raise PermissionError(
                "Proposal preview must be approved before proposal execute "
                f"(state={stored.state})"
            )

        self._proposal_store.update_state(proposal_id, ProposalState.APPROVED)

        try:
            result = self.execute_preview(
                preview_id,
                actor_id=actor_id,
                actor_role=actor_role,
                content_hash=content_hash,
            )
            self._proposal_store.update_state(
                proposal_id,
                ProposalState.COMPLETED if result.get("status") == "success" else ProposalState.FAILED,
                result_summary=result.get("reason") or result.get("status"),
            )
            return {
                "message": "Proposal approved and executed",
                "result": {
                    "status": result.get("status"),
                    "steps": result.get("steps") or [],
                    "reason": result.get("reason") or "",
                },
                "preview_id": preview_id,
                "content_hash": result.get("content_hash"),
            }
        except Exception as exc:
            self._proposal_store.update_state(
                proposal_id, ProposalState.FAILED, result_summary=str(exc)
            )
            raise

    def deny_proposal(self, proposal_id: str, reason: str = "") -> None:
        """Deny a proposal."""
        proposal = self._proposal_store.get(proposal_id)
        if not proposal:
            raise KeyError(f"Proposal not found: {proposal_id}")
        self._proposal_store.update_state(
            proposal_id, ProposalState.DENIED, result_summary=reason
        )

    # ── Tier 4: Audit ────────────────────────────────────────────────────

    def get_audit_proposals(
        self, state: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Get proposal history for audit."""
        proposals = self.list_proposals(state=state)
        return proposals[:limit]

    def get_detections(self) -> list[dict[str, Any]]:
        """Run all detectors and return findings."""
        results = self._detection_engine.run_all()
        return [asdict(r) for r in results]

    def get_notification_stats(self) -> dict[str, Any]:
        """Return notification buffer stats."""
        # NotificationManager requires a SlackBot which we don't have
        # in the web context. Return basic stats from proposal store.
        pending = self._proposal_store.list_pending()
        return {
            "urgent_count": len([p for p in pending if p.scope_impact == "high"]),
            "buffered_count": len(pending),
            "last_digest_time": None,
        }

    # ── Tier 5: Chat Routing ─────────────────────────────────────────────

    def dispatch_from_chat(  # noqa: C901
        self, request: Any
    ) -> dict[str, Any]:
        """Bridge Gantry chat dispatch to the real Dispatcher.

        Creates a work queue task, runs governance checks, and dispatches
        through the full Analyze → Brief → Provision → Execute → Review
        lifecycle.

        Args:
            request: DispatchRequest from the chat endpoint.

        Returns:
            Dict with dispatch result suitable for JSON serialisation.
        """
        try:
            from nebulus_swarm.overlord.dispatcher import Dispatcher
            from nebulus_swarm.overlord.work_queue import WorkQueue
            from nebulus_swarm.overlord.mirrors import MirrorManager
            from nebulus_swarm.overlord.governance import GovernanceEngine
        except ImportError:
            logger.warning(
                "Dispatcher modules not available; refusing ungated fallback"
            )
            return {
                "status": "failed",
                "task_id": "",
                "reason": (
                    "Dispatcher unavailable; ungated execute_task fallback "
                    "is disabled (Phase 0)"
                ),
            }

        # Infer project from context or task parser
        project = None
        if hasattr(request, "context") and request.context:
            project = getattr(request.context, "active_project", None)

        if not project:
            try:
                plan = self._task_parser.parse(request.user_message)
                if plan.scope and hasattr(plan.scope, "projects"):
                    projects = plan.scope.projects
                    if projects:
                        project = projects[0]
            except Exception:
                logger.debug("TaskParser could not extract project")

        if not project:
            project = "unknown"

        # Extract token budget
        token_budget = 50000
        if hasattr(request, "context") and request.context:
            token_budget = getattr(request.context, "token_budget", 50000) or 50000

        # Create work queue task
        queue = WorkQueue()
        task_id = queue.add_task(
            title=request.user_message[:100],
            project=project,
            description=request.user_message,
            token_budget=token_budget,
        )

        # Transition backlog → active (required before dispatch)
        queue.transition(task_id, "active", changed_by="gantry-chat")

        # Run governance check — missing/None/error fails closed (Phase 0).
        gov_result = self.run_governance_check(request.user_message, project)
        if not isinstance(gov_result, dict) or not gov_result.get("approved"):
            violations = (
                gov_result.get("violations", [])
                if isinstance(gov_result, dict)
                else []
            )
            reason = (
                violations[0]["message"]
                if violations
                else "Governance rejected (missing or failed check)"
            )
            queue.transition(
                task_id, "failed", changed_by="gantry-chat",
                reason=f"Governance: {reason}",
            )
            return {
                "status": "failed",
                "task_id": task_id,
                "reason": f"Governance: {reason}",
                "violations": violations,
            }

        # Build Dispatcher dependencies
        workspace_root = (
            self._config.workspace_root
            if hasattr(self._config, "workspace_root")
            else None
        )
        mirrors = MirrorManager(workspace_root) if workspace_root else MirrorManager()
        gov_engine = GovernanceEngine(
            self._config, queue, workspace_root=workspace_root,
        )

        # Build workers dict from available worker types
        workers: dict[str, Any] = {}
        try:
            from nebulus_swarm.overlord.workers.claude import ClaudeWorker
            from nebulus_swarm.overlord.workers.gemini import GeminiWorker
            from nebulus_swarm.overlord.workers.local import LocalWorker

            for WorkerClass in (ClaudeWorker, GeminiWorker, LocalWorker):
                try:
                    w = WorkerClass()
                    workers[w.worker_type] = w
                except Exception:
                    logger.debug("Worker %s not available", WorkerClass.__name__)
        except ImportError:
            logger.warning("Worker modules not available")

        if not workers:
            queue.transition(
                task_id, "failed", changed_by="gantry-chat",
                reason="No workers available",
            )
            return {
                "status": "failed",
                "task_id": task_id,
                "reason": "No workers available",
            }

        # Instantiate and call Dispatcher
        role = getattr(request, "role", "default") or "default"
        dispatcher = Dispatcher(
            queue=queue,
            config=self._config,
            mirrors=mirrors,
            workers=workers,
            governance=gov_engine,
        )

        try:
            result = dispatcher.dispatch_task(task_id, role=role)
        except Exception as exc:
            logger.warning("Dispatcher failed: %s", exc)
            return {
                "status": "failed",
                "task_id": task_id,
                "reason": str(exc),
            }

        # Translate DispatchResultRecord to dict
        return {
            "status": "completed",
            "task_id": result.task_id,
            "worker": result.worker_id,
            "model": result.model_id,
            "tokens_used": result.tokens_used,
            "review_status": result.review_status,
            "output": (result.output_log or "")[:500],
            "reason": "",
        }

    def get_budget_status(self) -> dict[str, Any]:
        """Return daily budget/cost status for the situation map.

        Queries WorkQueue for daily token usage and cost ledger data.
        Returns zeros with a flag when data is unavailable.
        """
        try:
            from nebulus_swarm.overlord.work_queue import WorkQueue

            queue = WorkQueue()
            usage = queue.get_daily_usage() if hasattr(queue, "get_daily_usage") else {}
            tokens_used = usage.get("tokens_used", 0)
            token_ceiling = usage.get("token_ceiling", 200000)
            cost_used = usage.get("cost_usd", 0.0)
            cost_ceiling = usage.get("cost_ceiling_usd", 10.0)
            pct = (tokens_used / token_ceiling * 100) if token_ceiling > 0 else 0.0
            return {
                "tokens_used_today": tokens_used,
                "token_ceiling": token_ceiling,
                "cost_usd_today": round(cost_used, 2),
                "cost_ceiling_usd": round(cost_ceiling, 2),
                "usage_pct": round(pct, 1),
            }
        except Exception as exc:
            logger.warning("Could not get budget status: %s", exc)
            return {
                "tokens_used_today": 0,
                "token_ceiling": 200000,
                "cost_usd_today": 0.0,
                "cost_ceiling_usd": 10.0,
                "usage_pct": 0.0,
            }

    def get_active_dispatches(self) -> list[dict[str, Any]]:
        """Return currently active/dispatched tasks for status display."""
        try:
            from nebulus_swarm.overlord.work_queue import WorkQueue

            queue = WorkQueue()
            active = queue.list_tasks(status="dispatched")
            return [
                {
                    "id": t.id,
                    "title": t.title,
                    "project": t.project,
                    "status": t.status,
                }
                for t in active
            ]
        except Exception as exc:
            logger.warning("Could not list active dispatches: %s", exc)
            return []

    def halt_all(self) -> dict[str, Any]:
        """Emergency stop — cancel all dispatched tasks and stop daemon."""
        cancelled = 0
        try:
            from nebulus_swarm.overlord.work_queue import WorkQueue

            queue = WorkQueue()
            for task in queue.list_tasks(status="dispatched"):
                queue.transition(task.id, "failed", "overlord-ui", reason="halted from Gantry")
                cancelled += 1
            for task in queue.list_tasks(status="active"):
                if getattr(task, "locked_by", None):
                    queue.transition(task.id, "failed", "overlord-ui", reason="halted from Gantry")
                    cancelled += 1
        except Exception as exc:
            logger.warning("Queue halt failed: %s", exc)

        daemon_stopped = False
        if _OverlordDaemon is not None:
            try:
                pid = _OverlordDaemon.read_pid()
                if pid and _OverlordDaemon.check_running(pid):
                    _OverlordDaemon.stop_daemon(timeout=5.0)
                    daemon_stopped = True
            except Exception as exc:
                logger.warning("Daemon stop failed: %s", exc)

        return {
            "message": f"Halted: {cancelled} task(s) cancelled, daemon {'stopped' if daemon_stopped else 'not running'}",
            "tasks_cancelled": cancelled,
            "daemon_stopped": daemon_stopped,
        }

    def run_governance_check(
        self, task_text: str, project_name: str | None = None
    ) -> dict[str, Any]:
        """Run governance pre-dispatch check for a chat-initiated task.

        Returns a dict with 'approved' and 'violations' keys.
        """
        try:
            from nebulus_swarm.overlord.governance import GovernanceEngine
            from nebulus_swarm.overlord.work_queue import WorkQueue, Task

            queue = WorkQueue()
            engine = GovernanceEngine(
                self._config, queue,
                workspace_root=self._config.workspace_root
                if hasattr(self._config, "workspace_root")
                else None,
            )

            # Build a minimal task for the check
            import uuid

            task = Task(
                id=str(uuid.uuid4()),
                title=task_text[:100],
                project=project_name or "unknown",
                status="active",
                description=task_text,
            )

            pc = self._config.projects.get(project_name) if project_name else None
            if pc is None:
                # Phase 0: unknown project fails closed (no silent skip).
                return {
                    "approved": False,
                    "violations": [
                        {
                            "rule": "unknown_project",
                            "severity": "block",
                            "message": (
                                "Governance: unknown or missing project config"
                            ),
                        }
                    ],
                }

            result = engine.pre_dispatch_check(task, pc)
            return {
                "approved": result.approved,
                "violations": [
                    {
                        "rule": v.rule,
                        "severity": v.severity,
                        "message": v.message,
                    }
                    for v in result.violations
                ],
            }
        except ImportError:
            logger.info("Governance modules not available; failing closed")
            return {
                "approved": False,
                "violations": [
                    {
                        "rule": "governance_unavailable",
                        "severity": "block",
                        "message": "Governance modules unavailable",
                    }
                ],
            }
        except Exception as exc:
            logger.warning("Governance check failed (fail closed): %s", exc)
            return {
                "approved": False,
                "violations": [
                    {
                        "rule": "governance_error",
                        "severity": "block",
                        "message": f"Governance check error: {exc}",
                    }
                ],
            }


# ── Singleton with lazy init ────────────────────────────────────────────────

_service_instance: OverlordService | None = None
_service_error: str | None = None


def get_overlord_service() -> OverlordService:
    """Get or create the singleton OverlordService.

    Raises RuntimeError if overlord is not available.
    """
    global _service_instance, _service_error

    if _service_instance is not None:
        return _service_instance

    if _service_error is not None:
        raise RuntimeError(_service_error)

    try:
        _service_instance = OverlordService()
        return _service_instance
    except (RuntimeError, FileNotFoundError) as exc:
        _service_error = str(exc)
        raise RuntimeError(_service_error) from exc


def reset_overlord_service() -> None:
    """Reset the singleton (useful for testing)."""
    global _service_instance, _service_error
    _service_instance = None
    _service_error = None
