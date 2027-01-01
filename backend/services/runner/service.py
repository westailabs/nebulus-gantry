"""Runner orchestration: task -> plan -> frozen preview -> deny / approve + apply once.

Plan and apply run in-process unless ``GANTRY_RUNNER_URL`` / ``GANTRY_APPLY_URL``
point at the gantry-runner / gantry-apply services. Worktree create/cleanup is
always delegated to gantry-apply when ``GANTRY_APPLY_URL`` is set (the only
writer). Approval is never implicit: planning only creates a preview.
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
from backend.services.redact import redact_explicit_secrets
from backend.services.runner.apply_service import (
    ApplyResult,
    already_applied_result,
    apply_diff,
)
from backend.services.runner.diffs import (
    diff_paths,
    diff_secret_warnings,
    mask_diff_record,
    refuse_added_secrets,
    removed_secret_notices,
    sensitive_diff_paths,
)
from backend.services.runner.errors import ApplyError, RemoteServiceError, RunnerError, TaskNotFound
from backend.services.runner.plan_patch import (
    delete_plan_diff,
    hold_apply_lock,
    load_checked_plan_diff,
    raw_diff_sha256,
    write_plan_diff,
)
from backend.services.runner.internal_auth import INTERNAL_TOKEN_HEADER, apply_token, runner_token
from backend.services.runner.task_store import Task, TaskStore, get_task_store
from backend.services.runner.worktree import get_or_create_worktree, worktree_path_for

logger = logging.getLogger(__name__)

ACTION_TYPE = "runner.plan_apply"
_REMOTE_TIMEOUT = httpx.Timeout(630.0, connect=10.0)

AuditHook = Callable[[str, dict[str, Any]], None]


def _post_remote(url: str, body: dict[str, Any], *, token: str) -> dict[str, Any]:
    if not token:
        raise RemoteServiceError(
            f"Refusing to call {url}: internal token is blank (fail closed)"
        )
    headers = {INTERNAL_TOKEN_HEADER: token}
    try:
        response = httpx.post(url, json=body, headers=headers, timeout=_REMOTE_TIMEOUT)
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

    def _ensure_worktree(self, task_id: str) -> str:
        """Create the worktree via gantry-apply (remote) or in-process (tests only)."""
        if settings.apply_url:
            data = _post_remote(
                f"{settings.apply_url}/internal/ensure_worktree",
                {"task_id": task_id},
                token=apply_token(),
            )
            return str(data["worktree_path"])
        # In-process fallback for unit tests (no compose services).
        return str(get_or_create_worktree(task_id))

    def _plan(self, task: Task, worktree_path: str) -> PlanResult:
        if settings.runner_url:
            data = _post_remote(
                f"{settings.runner_url}/internal/plan",
                {"task_id": task.id, "prompt": task.prompt, "worktree_path": worktree_path},
                token=runner_token(),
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
        worktree = self._ensure_worktree(task.id)
        # Sanity: path must match the deterministic location for this task.
        expected = str(worktree_path_for(task.id).resolve())
        if str(worktree) != expected and settings.apply_url:
            # Remote may resolve slightly differently; still require it under root.
            from backend.services.runner.worktree import assert_within_root

            assert_within_root(worktree)
        try:
            plan = self._plan(task, worktree)
            refuse_added_secrets(plan.diff)
            paths = diff_paths(plan.diff)
        except RunnerError as exc:
            delete_plan_diff(task.id)
            self.tasks.update(
                task.id,
                status=ts.STATUS_FAILED,
                error=redact_explicit_secrets(str(exc)),
            )
            raise
        write_plan_diff(task.id, plan.diff)
        payload = {
            "task_id": task.id,
            "diff": mask_diff_record(plan.diff),
            "raw_diff_sha256": raw_diff_sha256(plan.diff),
            "plan": {"steps": plan.steps, "summary": plan.summary, "adapter": plan.adapter},
            "worktree_path": worktree,
            "sensitive_paths": sensitive_diff_paths(paths),
            "secret_warnings": diff_secret_warnings(plan.diff),
            "removed_secrets": removed_secret_notices(plan.diff),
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
            worktree_path=worktree,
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
        if preview.is_expired() and self._current_task(preview) is not None:
            delete_plan_diff(str(preview.payload.get("task_id") or ""))
        return preview

    def discard_expired_plan(self, preview_id: str) -> None:
        preview = self.get_preview(preview_id)
        if preview.is_expired() and self._current_task(preview) is not None:
            delete_plan_diff(str(preview.payload.get("task_id") or ""))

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
            delete_plan_diff(task.id)
        if task is not None:
            self.tasks.update(task.id, status=ts.STATUS_DENIED)
        return denied

    def _apply(self, preview: ActionPreview, pending_id: int | None = None) -> ApplyResult:
        payload = preview.payload
        task_id = str(payload.get("task_id") or "")
        expected = str(payload.get("raw_diff_sha256") or "")
        if settings.apply_url:
            data = _post_remote(
                f"{settings.apply_url}/internal/apply",
                {
                    "preview_id": preview.preview_id,
                    "content_hash": preview.content_hash,
                    "payload": payload,
                    "pending_id": pending_id,
                },
                token=apply_token(),
            )
            delete_plan_diff(task_id)
            return ApplyResult(**data)
        try:
            from backend.services.runner.plan_patch import plan_diff_path

            with hold_apply_lock(task_id):
                if not plan_diff_path(task_id).is_file():
                    prior = already_applied_result(
                        preview.preview_id, str(payload.get("worktree_path") or "")
                    )
                    if prior is not None:
                        return prior
                raw = load_checked_plan_diff(task_id, expected)
                return apply_diff(
                    preview.preview_id,
                    raw,
                    payload["worktree_path"],
                    pending_id=pending_id,
                )
        finally:
            delete_plan_diff(task_id)

    def approve_and_apply(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        content_hash: str,
        audit: AuditHook | None = None,
        pending_id: int | None = None,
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
            result = self._apply(consumed, pending_id=pending_id)
        except (ApplyError, RunnerError) as exc:
            delete_plan_diff(str(consumed.payload.get("task_id") or ""))
            if task is not None:
                self.tasks.update(
                    task.id,
                    status=ts.STATUS_FAILED,
                    error=redact_explicit_secrets(str(exc)),
                )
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
