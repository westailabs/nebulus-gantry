"""Runner task API: plan -> frozen preview -> approve/deny -> apply once.

GET routes: a task or preview is visible to its creator and to admins.
Mutating routes (create/plan/approve/deny/apply) are **admin-only** (P20-6).
Gated state changes write ``record_required`` audit events first and fail closed.
"""
from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session as DBSession

from backend.dependencies import get_db
from backend.models.audit_event import AuditEvent
from backend.routers.admin import require_admin
from backend.routers.auth import get_current_user
from backend.schemas.tasks import ApprovePreviewRequest, CreateTaskRequest
from backend.services.audit_service import (
    AuditService,
    AuditWriteError,
    append_apply_outcome,
    clear_apply_in_progress,
    clear_preview_locked,
    client_ip,
    ensure_pending_apply_result,
    event_to_dict,
    mark_apply_in_progress,
    mark_preview_locked,
    record_applied_marker,
)
from backend.services.preview_store import (
    ActionPreview,
    PreviewAlreadyApplied,
    PreviewDenied,
    PreviewError,
    PreviewExpired,
    PreviewNotApproved,
    PreviewNotFound,
    PreviewOwnerMismatch,
)
from backend.services.redact import redact_explicit_secrets
from backend.services.runner.errors import (
    ApplyError,
    InvalidDiffError,
    RemoteServiceError,
    RunnerBinaryNotFound,
    RunnerError,
    TaskNotFound,
)
from backend.services.runner.service import RunnerService, get_runner_service
from backend.services.runner.task_store import Task

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

RESOURCE_TYPE = "runner_task"

# Serialize approve/deny per preview so concurrent requests cannot orphan rows.
_approve_locks: dict[str, threading.Lock] = {}
_approve_lock_refs: dict[str, int] = {}
_approve_locks_guard = threading.Lock()


@contextmanager
def _preview_approve_lock(preview_id: str) -> Iterator[threading.Lock]:
    with _approve_locks_guard:
        lock = _approve_locks.get(preview_id)
        if lock is None:
            lock = threading.Lock()
            _approve_locks[preview_id] = lock
        _approve_lock_refs[preview_id] = _approve_lock_refs.get(preview_id, 0) + 1
    lock.acquire()
    mark_preview_locked(preview_id)
    try:
        yield lock
    finally:
        clear_preview_locked(preview_id)
        lock.release()
        with _approve_locks_guard:
            remaining = _approve_lock_refs.get(preview_id, 1) - 1
            if remaining <= 0:
                _approve_lock_refs.pop(preview_id, None)
                current = _approve_locks.get(preview_id)
                if current is lock:
                    _approve_locks.pop(preview_id, None)
            else:
                _approve_lock_refs[preview_id] = remaining


def acquire_preview_lock_for_test(preview_id: str) -> threading.Lock:
    """Return the raw lock object (tests hold it with ``with lock``)."""
    with _approve_locks_guard:
        lock = _approve_locks.get(preview_id)
        if lock is None:
            lock = threading.Lock()
            _approve_locks[preview_id] = lock
        return lock


def _is_admin(user) -> bool:
    return getattr(user, "role", None) == "admin"


def _can_access(user, owner_id: int | None) -> bool:
    return _is_admin(user) or (owner_id is not None and owner_id == getattr(user, "id", None))


def _load_task(svc: RunnerService, task_id: str, user) -> Task:
    try:
        task = svc.get_task(task_id)
    except TaskNotFound as exc:
        raise HTTPException(status_code=404, detail=_safe_error_text(exc)) from exc
    if not _can_access(user, task.created_by):
        raise HTTPException(status_code=403, detail="Not allowed to access this task")
    return task


def _safe_error_text(exc: Exception) -> str:
    return redact_explicit_secrets(str(exc))[:300]


def _preview_view(preview: ActionPreview) -> dict[str, Any]:
    from backend.services.runner.diffs import (
        approval_diff_view,
        diff_secret_warnings,
        mask_diff_record,
        removed_secret_notices,
    )
    from backend.services.runner.plan_patch import (
        plan_diff_path,
        raw_diff_sha256,
        read_plan_diff,
    )

    data = preview.to_dict()
    payload = dict(preview.payload)
    task_id = str(payload.get("task_id") or "")
    expected = str(payload.get("raw_diff_sha256") or "")
    raw = ""
    superseded = False
    if task_id and not preview.is_expired():
        try:
            if plan_diff_path(task_id).is_file():
                raw = read_plan_diff(task_id)
        except Exception:
            raw = ""
        if raw and expected and raw_diff_sha256(raw) != expected:
            raw = ""
            superseded = True
    if raw:
        display_diff = approval_diff_view(raw)
        payload["secret_warnings"] = diff_secret_warnings(raw)
        payload["removed_secrets"] = removed_secret_notices(raw)
    else:
        display_diff = mask_diff_record(str(payload.get("diff") or ""))
    payload["diff"] = display_diff
    payload["superseded"] = superseded
    data["payload"] = payload
    data["task_id"] = payload.get("task_id")
    data["diff"] = display_diff
    data["plan"] = payload.get("plan", {})
    data["expired"] = preview.is_expired()
    data["superseded"] = superseded
    return data


def _audit_hook(db: DBSession, request: Request, user, task_id: str | None):
    def hook(action: str, detail: dict[str, Any]) -> None:
        AuditService(db).record_required(
            action,
            user=user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            detail={**detail, "task_id": task_id},
        )
    return hook


def _preview_http_error(exc: Exception) -> HTTPException:
    detail = _safe_error_text(exc)
    if isinstance(exc, AuditWriteError):
        return HTTPException(status_code=503, detail=detail)
    if isinstance(exc, PreviewNotFound):
        return HTTPException(status_code=404, detail=detail)
    if isinstance(exc, PreviewExpired):
        return HTTPException(status_code=410, detail=detail)
    if isinstance(exc, (PreviewAlreadyApplied, PreviewDenied)):
        return HTTPException(status_code=409, detail=detail)
    if isinstance(exc, (PreviewNotApproved, PreviewOwnerMismatch)):
        return HTTPException(status_code=403, detail=detail)
    if isinstance(exc, (ApplyError, InvalidDiffError)):
        return HTTPException(status_code=422, detail=detail)
    if isinstance(exc, RemoteServiceError):
        return HTTPException(status_code=502, detail=detail)
    return HTTPException(status_code=400, detail=detail)


def _load_preview(svc: RunnerService, preview_id: str, user) -> ActionPreview:
    try:
        preview = svc.get_preview(preview_id)
    except PreviewNotFound as exc:
        raise HTTPException(status_code=404, detail=_safe_error_text(exc)) from exc
    if not _can_access(user, preview.created_by):
        raise HTTPException(status_code=403, detail="Not allowed to access this preview")
    return preview


@router.post("", status_code=201, include_in_schema=False)
@router.post("/", status_code=201)
def create_task(
    body: CreateTaskRequest,
    user=Depends(require_admin),
    svc: RunnerService = Depends(get_runner_service),
):
    try:
        task = svc.create_task(body.prompt, created_by=user.id)
    except RunnerError as exc:
        raise HTTPException(status_code=400, detail=_safe_error_text(exc)) from exc
    return task.to_dict()


@router.get("", include_in_schema=False)
@router.get("/")
def list_tasks(
    user=Depends(get_current_user),
    svc: RunnerService = Depends(get_runner_service),
):
    """List tasks visible to the caller (own tasks, or all for admin)."""
    items = []
    for task in svc.tasks.list():
        if _can_access(user, task.created_by):
            items.append(task.to_dict())
    return {"tasks": items}


@router.get("/previews/{preview_id}")
def get_preview(
    preview_id: str,
    user=Depends(get_current_user),
    svc: RunnerService = Depends(get_runner_service),
):
    return _preview_view(_load_preview(svc, preview_id, user))


@router.post("/previews/{preview_id}/deny")
def deny_preview(
    preview_id: str,
    request: Request,
    user=Depends(require_admin),
    svc: RunnerService = Depends(get_runner_service),
    db: DBSession = Depends(get_db),
):
    with _preview_approve_lock(preview_id):
        preview = _load_preview(svc, preview_id, user)
        try:
            denied = svc.deny_preview(
                preview_id,
                actor_id=user.id,
                actor_role=user.role,
                audit=_audit_hook(db, request, user, preview.payload.get("task_id")),
            )
        except (PreviewError, AuditWriteError) as exc:
            raise _preview_http_error(exc) from exc
        return _preview_view(denied)


def _append_apply_error(
    db: DBSession,
    pending_event,
    *,
    user,
    request: Request,
    preview_id: str,
    task_id: str | None,
    exc: Exception,
) -> None:
    """Append an error outcome for ``pending_event``; raise 503 if that write fails."""
    try:
        append_apply_outcome(
            db,
            pending_event,
            user=user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview_id,
                "task_id": task_id,
                "outcome": "error",
                "error": _safe_error_text(exc),
            },
            fail_closed=True,
        )
    except AuditWriteError as audit_exc:
        raise HTTPException(
            status_code=503,
            detail=(
                f"Apply failed ({_safe_error_text(exc)}); "
                f"audit write also failed: {_safe_error_text(audit_exc)}"
            ),
        ) from audit_exc


def _append_apply_success(
    db: DBSession,
    pending_event,
    *,
    user,
    request: Request,
    result_detail: dict[str, Any],
) -> bool:
    """Append applied marker then outcome. Returns True when audit is incomplete."""
    try:
        record_applied_marker(
            db,
            pending_id=pending_event.id,
            preview_id=str(result_detail.get("preview_id")),
            task_id=result_detail.get("task_id"),
            user=user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            extra={
                "post_hash": result_detail.get("post_hash"),
                "paths": result_detail.get("paths"),
            },
        )
    except AuditWriteError:
        # Marker is best-effort after a successful apply; still try the outcome row.
        AuditService(db).record(
            "runner.apply_applied",
            user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            detail={
                "pending_id": pending_event.id,
                "preview_id": result_detail.get("preview_id"),
                "task_id": result_detail.get("task_id"),
                "outcome": "applied_marker",
                "audit_degraded": True,
            },
        )
    try:
        append_apply_outcome(
            db,
            pending_event,
            user=user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            detail=result_detail,
            fail_closed=True,
        )
        return False
    except AuditWriteError:
        append_apply_outcome(
            db,
            pending_event,
            user=user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            detail={**result_detail, "audit_degraded": True, "audit_incomplete": True},
            fail_closed=False,
        )
        return True


def _approve_preview_locked(
    preview_id: str,
    body: ApprovePreviewRequest,
    request: Request,
    user,
    svc: RunnerService,
    db: DBSession,
):
    preview = _load_preview(svc, preview_id, user)
    task_id = preview.payload.get("task_id")
    # Plumb R4-2: validate before writing pending so 409s leave no orphan row.
    try:
        svc.previews.validate_for_approve(
            preview_id,
            actor_id=user.id,
            actor_role=user.role,
            expected_hash=body.content_hash,
        )
    except PreviewError as exc:
        raise _preview_http_error(exc) from exc

    # Pending row before mutate (P20-10 / R2-7); reuse open pending on retry (R4-3).
    try:
        pending_event = ensure_pending_apply_result(
            db,
            user=user,
            resource_type=RESOURCE_TYPE,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview_id,
                "task_id": task_id,
                "outcome": "pending",
            },
        )
    except AuditWriteError as audit_exc:
        raise HTTPException(
            status_code=503,
            detail=f"Cannot record pending apply audit: {_safe_error_text(audit_exc)}",
        ) from audit_exc
    mark_apply_in_progress(pending_event.id, preview_id)
    try:
        try:
            consumed, result = svc.approve_and_apply(
                preview_id,
                actor_id=user.id,
                actor_role=user.role,
                content_hash=body.content_hash,
                audit=_audit_hook(db, request, user, task_id),
                pending_id=pending_event.id,
            )
        except (PreviewError, AuditWriteError, RunnerError) as exc:
            # Close the pending row for apply failures and races (Lookout R5-1).
            _append_apply_error(
                db,
                pending_event,
                user=user,
                request=request,
                preview_id=preview_id,
                task_id=task_id,
                exc=exc,
            )
            raise _preview_http_error(exc) from exc
        result_detail = {
            "preview_id": preview_id,
            "task_id": task_id,
            "outcome": "applied" if result.applied else "noop",
            "post_hash": result.post_hash,
            "paths": result.paths,
        }
        audit_incomplete = _append_apply_success(
            db,
            pending_event,
            user=user,
            request=request,
            result_detail=result_detail,
        )
    finally:
        clear_apply_in_progress(pending_event.id, preview_id)
    payload = {
        "preview": _preview_view(consumed),
        "result": result.to_dict(),
        "task": svc.get_task(task_id).to_dict(),
    }
    if audit_incomplete:
        payload["audit_incomplete"] = True
    return payload


@router.post("/previews/{preview_id}/approve")
def approve_preview(
    preview_id: str,
    body: ApprovePreviewRequest,
    request: Request,
    user=Depends(require_admin),
    svc: RunnerService = Depends(get_runner_service),
    db: DBSession = Depends(get_db),
):
    """Approve and apply the frozen diff once. Requires ``confirm: true`` (separate confirm step)."""
    if body.confirm is not True:
        raise HTTPException(status_code=400, detail="Approval requires confirm=true")
    with _preview_approve_lock(preview_id):
        return _approve_preview_locked(preview_id, body, request, user, svc, db)


@router.get("/{task_id}")
def get_task(
    task_id: str,
    user=Depends(get_current_user),
    svc: RunnerService = Depends(get_runner_service),
):
    return _load_task(svc, task_id, user).to_dict()


@router.post("/{task_id}/plan")
def plan_task(
    task_id: str,
    request: Request,
    user=Depends(require_admin),
    svc: RunnerService = Depends(get_runner_service),
    db: DBSession = Depends(get_db),
):
    """Run the adapter in plan mode and freeze its diff as a preview. Does not approve."""
    task = _load_task(svc, task_id, user)
    hook = _audit_hook(db, request, user, task.id)
    try:
        from backend.config import settings

        hook(
            "runner.plan",
            {
                "adapter": _adapter_name(),
                "mock_adapter": settings.runner_adapter == "mock",
                "gantry_env": settings.gantry_env or None,
            },
        )
        task, preview = svc.run_plan(task.id, actor_id=user.id, actor_role=user.role)
        try:
            hook("runner.preview", {"preview_id": preview.preview_id, "content_hash": preview.content_hash})
        except AuditWriteError:
            svc.previews.deny(preview.preview_id, actor_id=user.id, actor_role=user.role)
            raise
    except AuditWriteError as exc:
        raise _preview_http_error(exc) from exc
    except RunnerBinaryNotFound as exc:
        raise HTTPException(status_code=503, detail=_safe_error_text(exc)) from exc
    except InvalidDiffError as exc:
        raise HTTPException(status_code=422, detail=_safe_error_text(exc)) from exc
    except RemoteServiceError as exc:
        raise HTTPException(status_code=502, detail=_safe_error_text(exc)) from exc
    except RunnerError as exc:
        raise HTTPException(status_code=500, detail=_safe_error_text(exc)) from exc
    return {"task": task.to_dict(), "preview": _preview_view(preview)}


@router.get("/{task_id}/audit")
def task_audit(
    task_id: str,
    user=Depends(get_current_user),
    svc: RunnerService = Depends(get_runner_service),
    db: DBSession = Depends(get_db),
):
    task = _load_task(svc, task_id, user)
    rows = (
        db.query(AuditEvent)
        .filter(AuditEvent.action.like("runner.%"), AuditEvent.detail.contains(task.id))
        .order_by(AuditEvent.id.asc())
        .all()
    )
    events = []
    for row in rows:
        try:
            detail = json.loads(row.detail or "{}")
        except ValueError:
            continue
        if detail.get("task_id") == task.id:
            events.append(event_to_dict(row))
    return {"task_id": task.id, "events": events}


def _adapter_name() -> str:
    from backend.config import settings

    return "remote" if settings.runner_url else settings.runner_adapter
