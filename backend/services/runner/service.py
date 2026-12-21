"""Runner orchestration: task -> plan -> frozen preview -> deny / approve + apply once.

Plan and apply run in-process unless ``GANTRY_RUNNER_URL`` / ``GANTRY_APPLY_URL``
point at the gantry-runner / gantry-apply services. Approval is never implicit:
planning only creates a preview.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

import httpx

from backend.config import settings
from backend.services.preview_store import (
    ActionPreview,
    PreviewNotFound,
    PreviewStore,
    get_preview_store,
)
from backend.services.runner import task_store as ts
from backend.services.runner.adapters import get_adapter
from backend.services.runner.adapters.base import PlanResult
from backend.services.runner.apply_service import ApplyResult, apply_diff
from backend.services.runner.diffs import diff_paths
from backend.services.runner.errors import ApplyError, RemoteServiceError, RunnerError, TaskNotFound
from backend.services.runner.task_store import Task, TaskStore, get_task_store
from backend.services.runner.worktree import get_or_create_worktree

logger = logging.getLogger(__name__)

ACTION_TYPE = "runner.plan_apply"
INTERNAL_TOKEN_HEADER = "X-Gantry-Internal-Token"
_REMOTE_TIMEOUT = httpx.Timeout(330.0, connect=10.0)

AuditHook = Callable[[str, dict[str, Any]], None]


def _remote_headers() -> dict[str, str]:
    return {INTERNAL_TOKEN_HEADER: settings.internal_token} if settings.internal_token else {}


def _post_remote(url: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        response = httpx.post(url, json=body, headers=_remote_headers(), timeout=_REMOTE_TIMEOUT)
    except httpx.HTTPError as exc:
        raise RemoteServiceError(f"Could not reach {url}: {exc}") from exc
    if response.status_code >= 400:
        detail = response.text[:500]
        try:
            detail = str(response.json().get("detail", detail))
        except ValueError:
            pass
        raise RemoteServiceError(f"{url} returned {response.status_code}: {detail}")
    return response.json()


class RunnerService:
    def __init__(
        self,
        tasks: TaskStore | None = None,
        previews: PreviewStore | None = None,
    ) -> None:
        self._tasks = tasks
        self._previews = previews

    @property
    def tasks(self) -> TaskStore:
        return self._tasks or get_task_store()

    @property
    def previews(self) -> PreviewStore:
        return self._previews or get_preview_store()

    def create_task(self, prompt: str, created_by: int | None) -> Task:
        prompt = (prompt or "").strip()
        if not prompt:
            raise RunnerError("Prompt must not be empty")
        return self.tasks.create(prompt, created_by)

    def get_task(self, task_id: str) -> Task:
        return self.tasks.get(task_id)

    def _plan(self, task: Task, worktree_path: str) -> PlanResult:
        if settings.runner_url:
            data = _post_remote(
                f"{settings.runner_url}/internal/plan",
                {"task_id": task.id, "prompt": task.prompt, "worktree_path": worktree_path},
            )
            return PlanResult.from_dict(data)
        return get_adapter().run_plan(task.id, task.prompt, worktree_path)

    def run_plan(
        self,
        task_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        ttl_seconds: int | None = None,
    ) -> tuple[Task, ActionPreview]:
        """Plan only: run the adapter and freeze its diff as a preview. Never approves or applies."""
        task = self.tasks.get(task_id)
        worktree = get_or_create_worktree(task.id)
        try:
            plan = self._plan(task, str(worktree))
            diff_paths(plan.diff)
        except RunnerError as exc:
            self.tasks.update(task.id, status=ts.STATUS_FAILED, error=str(exc))
            raise
        payload = {
            "task_id": task.id,
            "diff": plan.diff,
            "plan": {"steps": plan.steps, "summary": plan.summary, "adapter": plan.adapter},
            "worktree_path": str(worktree),
        }
        preview = self.previews.create(
            ACTION_TYPE,
            payload,
            created_by=actor_id,
            created_by_role=actor_role,
            ttl_seconds=ttl_seconds,
        )
        task = self.tasks.update(
            task.id,
            status=ts.STATUS_PLANNED,
            preview_id=preview.preview_id,
            worktree_path=str(worktree),
            plan_summary=plan.summary,
            error=None,
        )
        return task, preview

    def _current_task(self, preview: ActionPreview) -> Task | None:
        """The task whose latest preview this is (superseded previews do not move task status)."""
        try:
            task = self.tasks.get(str(preview.payload.get("task_id")))
        except TaskNotFound:
            return None
        return task if task.preview_id == preview.preview_id else None

    def get_preview(self, preview_id: str) -> ActionPreview:
        preview = self.previews.get(preview_id)
        if preview.action_type != ACTION_TYPE:
            raise PreviewNotFound(f"Preview not found: {preview_id}")
        return preview

    def deny_preview(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        audit: AuditHook | None = None,
    ) -> ActionPreview:
        """Deny a preview; the worktree is left untouched."""
        preview = self.get_preview(preview_id)
        self.previews.validate_for_deny(preview_id, actor_id=actor_id, actor_role=actor_role)
        if audit:
            audit("runner.deny", {"preview_id": preview_id, "content_hash": preview.content_hash})
        denied = self.previews.deny(preview_id, actor_id=actor_id, actor_role=actor_role)
        task = self._current_task(denied)
        if task is not None:
            self.tasks.update(task.id, status=ts.STATUS_DENIED)
        return denied

    def _apply(self, preview: ActionPreview) -> ApplyResult:
        payload = preview.payload
        if settings.apply_url:
            data = _post_remote(
                f"{settings.apply_url}/internal/apply",
                {
                    "preview_id": preview.preview_id,
                    "content_hash": preview.content_hash,
                    "diff": payload["diff"],
                    "worktree_path": payload["worktree_path"],
                },
            )
            return ApplyResult(**data)
        return apply_diff(preview.preview_id, payload["diff"], payload["worktree_path"])

    def approve_and_apply(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        content_hash: str,
        audit: AuditHook | None = None,
    ) -> tuple[ActionPreview, ApplyResult]:
        """Approve, consume once, then apply exactly the frozen diff.

        ``audit`` is called before each state change (``runner.approve``, then
        ``runner.apply``) and must raise to refuse; approval is rolled back if
        the apply audit fails. A replay raises ``PreviewAlreadyApplied`` before
        any file is touched.
        """
        store = self.previews
        preview = self.get_preview(preview_id)
        store.validate_for_approve(
            preview_id, actor_id=actor_id, actor_role=actor_role, expected_hash=content_hash,
        )
        if audit:
            audit("runner.approve", {"preview_id": preview_id, "content_hash": preview.content_hash})
        store.approve(preview_id, actor_id=actor_id, actor_role=actor_role, expected_hash=content_hash)
        try:
            if audit:
                audit("runner.apply", {
                    "preview_id": preview_id,
                    "content_hash": preview.content_hash,
                    "state": "applying",
                })
            consumed = store.consume(
                preview_id,
                actor_id=actor_id,
                actor_role=actor_role,
                expected_action_type=ACTION_TYPE,
                expected_hash=content_hash,
            )
        except Exception:
            store.revert_approval(preview_id)
            raise
        task = self._current_task(consumed)
        try:
            result = self._apply(consumed)
        except (ApplyError, RunnerError) as exc:
            if task is not None:
                self.tasks.update(task.id, status=ts.STATUS_FAILED, error=str(exc))
            raise
        if task is not None:
            self.tasks.update(task.id, status=ts.STATUS_APPLIED, error=None)
        return consumed, result


_service: RunnerService | None = None


def get_runner_service() -> RunnerService:
    global _service
    if _service is None:
        _service = RunnerService()
    return _service
