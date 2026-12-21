"""Overlord API router — visual control plane for the meta-orchestrator.

All endpoints require admin authentication.
Returns 503 when Overlord modules are unavailable or misconfigured.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session as DBSession

from backend.dependencies import get_db
from backend.routers.admin import require_admin
from backend.schemas.overlord import (
    ActiveDispatchListResponse,
    ApprovePreviewRequest,
    ApproveProposalRequest,
    ApproveProposalResponse,
    BudgetResponse,
    CreateDispatchPreviewRequest,
    CreateHaltPreviewRequest,
    CreateMemoryRequest,
    CreateMemoryResponse,
    DashboardResponse,
    DeleteMemoryResponse,
    DenyProposalRequest,
    DenyProposalResponse,
    DetectionListResponse,
    DispatchPreviewResponse,
    DispatchResultSchema,
    ExecuteTaskRequest,
    GraphResponse,
    HaltRequest,
    MemoryListResponse,
    NotificationStatsSchema,
    ParseTaskRequest,
    PlanSchema,
    ProjectStatusSchema,
    ProposalListResponse,
)
from backend.services.audit_service import AuditService, AuditWriteError, client_ip
from backend.services.overlord_service import OverlordService, get_overlord_service
from backend.services.preview_store import (
    PreviewAlreadyApplied,
    PreviewError,
    PreviewExpired,
    PreviewHashMismatch,
    PreviewNotApproved,
    PreviewNotFound,
    PreviewOwnerMismatch,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/overlord", tags=["overlord"])


def _get_service() -> OverlordService:
    """Dependency that provides the OverlordService or raises 503."""
    try:
        return get_overlord_service()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.get("/available")
def check_available():
    """Unauthenticated probe — returns whether Overlord modules are installed."""
    try:
        get_overlord_service()
        return {"available": True}
    except RuntimeError:
        return {"available": False}


# ── Tier 1: Ecosystem Dashboard ─────────────────────────────────────────────


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard(
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Scan all projects and return ecosystem dashboard."""
    return svc.get_dashboard()


@router.get("/scan/{project}", response_model=ProjectStatusSchema)
def scan_project(
    project: str,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Scan a single project."""
    try:
        return svc.scan_single_project(project)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown project: {project}")


@router.get("/graph", response_model=GraphResponse)
def get_graph(
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Return dependency graph as adjacency list + ASCII."""
    return svc.get_graph()


# ── Tier 2: Memory Browser ──────────────────────────────────────────────────


@router.get("/memory", response_model=MemoryListResponse)
def list_memory(
    query: str | None = Query(None),
    category: str | None = Query(None),
    project: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """List or search memory entries."""
    return svc.list_memory(query=query, category=category, project=project, limit=limit)


@router.post("/memory", response_model=CreateMemoryResponse, status_code=201)
def add_memory(
    body: CreateMemoryRequest,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Add a new memory entry."""
    entry_id = svc.add_memory(
        category=body.category, content=body.content, project=body.project
    )
    return {"id": entry_id, "message": "Memory created"}


@router.delete("/memory/{entry_id}", response_model=DeleteMemoryResponse)
def delete_memory(
    entry_id: str,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Delete a memory entry."""
    deleted = svc.delete_memory(entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Memory entry not found")
    return {"message": "Memory deleted"}


# ── Tier 3: Dispatch Console ────────────────────────────────────────────────


@router.post("/dispatch/parse", response_model=PlanSchema)
def parse_task(
    body: ParseTaskRequest,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Parse a natural-language task into a dispatch plan."""
    try:
        return svc.parse_task(body.task)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/dispatch/preview", response_model=DispatchPreviewResponse)
def create_dispatch_preview(
    body: CreateDispatchPreviewRequest,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Freeze a dispatch plan (payload + content hash + preview id)."""
    try:
        preview = svc.create_dispatch_preview(
            body.task,
            created_by=getattr(admin, "id", None),
            created_by_role=getattr(admin, "role", None),
            active_project=body.active_project,
            token_budget=body.token_budget,
        )
        AuditService(db).record_required(
            "overlord.preview_create",
            user=admin,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview["preview_id"],
                "content_hash": preview["content_hash"],
                "state": preview.get("state"),
            },
        )
        return preview
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/previews/{preview_id}/approve", response_model=DispatchPreviewResponse)
def approve_preview(
    preview_id: str,
    body: ApprovePreviewRequest,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Explicit approve step: created → approved (required before execute).

    Audit runs *before* state change so a failed audit never leaves an
    approved preview. Phase 0: self-approval is accepted (single-operator).

    R3-4 note: this legacy contract does not take ``confirm``; the strict
    separate-confirm step (``confirm: true``) is enforced on the runner
    ``POST /api/tasks/previews/{id}/approve`` route instead.
    """
    from backend.services.preview_store import get_preview_store

    try:
        store = get_preview_store()
        store.validate_for_approve(
            preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
            expected_hash=body.content_hash,
        )
        pending = store.get(preview_id)
        AuditService(db).record_required(
            "overlord.preview_approve",
            user=admin,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview_id,
                "content_hash": pending.content_hash,
                "state": "approved",
            },
        )
        return svc.approve_preview(
            preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
            content_hash=body.content_hash,
        )
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PreviewNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PreviewExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except PreviewAlreadyApplied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PreviewNotApproved, PreviewOwnerMismatch) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (PreviewHashMismatch, PreviewError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/halt/preview", response_model=DispatchPreviewResponse)
def create_halt_preview(
    body: CreateHaltPreviewRequest,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Mint an overlord.halt preview so chat/admin halt can share one flow."""
    try:
        preview = svc.create_halt_preview(
            created_by=getattr(admin, "id", None),
            created_by_role=getattr(admin, "role", None),
            reason=body.reason,
        )
        AuditService(db).record_required(
            "overlord.halt_preview_create",
            user=admin,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview["preview_id"],
                "content_hash": preview["content_hash"],
            },
        )
        return preview
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, PreviewError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/dispatch/execute", response_model=DispatchResultSchema)
def execute_task(  # noqa: C901
    body: ExecuteTaskRequest,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Apply an approved dispatch preview (validate → audit → consume; fail closed)."""
    from backend.services.preview_store import get_preview_store

    try:
        # Validate without consuming so a failed audit never runs the action.
        pending = get_preview_store().get(body.preview_id)
        if pending.action_type != "overlord.dispatch":
            raise PreviewError("Preview is not an overlord.dispatch preview")
        if pending.state != "approved":
            raise PreviewNotApproved(
                f"Preview is not approved (state={pending.state})"
            )
        if body.content_hash and body.content_hash != pending.content_hash:
            raise PreviewHashMismatch("Preview content hash mismatch")
        if pending.created_by is not None and pending.created_by != getattr(admin, "id", None):
            if getattr(admin, "role", None) != "admin":
                raise PreviewOwnerMismatch(
                    "Preview may only be consumed by its creator or an admin"
                )

        AuditService(db).record_required(
            "overlord.execute",
            user=admin,
            ip_address=client_ip(request),
            detail={"preview_id": body.preview_id, "content_hash": body.content_hash},
        )
        return svc.execute_preview(
            body.preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
            content_hash=body.content_hash,
        )
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PreviewNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PreviewExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except PreviewAlreadyApplied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PreviewNotApproved as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PreviewOwnerMismatch as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (PreviewHashMismatch, PreviewError, ValueError, KeyError, PermissionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/proposals", response_model=ProposalListResponse)
def list_proposals(
    state: str | None = Query(None),
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """List proposals, optionally filtered by state."""
    return {"proposals": svc.list_proposals(state=state)}


@router.post(
    "/proposals/{proposal_id}/preview",
    response_model=DispatchPreviewResponse,
)
def create_proposal_preview(
    proposal_id: str,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Freeze a proposal's current task as a dispatch preview."""
    try:
        preview = svc.create_proposal_preview(
            proposal_id,
            created_by=getattr(admin, "id", None),
            created_by_role=getattr(admin, "role", None),
        )
        AuditService(db).record_required(
            "overlord.proposal_preview_create",
            user=admin,
            ip_address=client_ip(request),
            detail={
                "proposal_id": proposal_id,
                "preview_id": preview["preview_id"],
                "content_hash": preview["content_hash"],
            },
        )
        return preview
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Proposal not found")
    except (ValueError, PreviewError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/approve", response_model=ApproveProposalResponse)
def approve_proposal(
    proposal_id: str,
    body: ApproveProposalRequest,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Approve a pending proposal by applying its frozen preview id."""
    try:
        AuditService(db).record_required(
            "overlord.proposal_approve",
            user=admin,
            ip_address=client_ip(request),
            detail={
                "proposal_id": proposal_id,
                "preview_id": body.preview_id,
            },
        )
        return svc.approve_proposal(
            proposal_id,
            body.preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
            content_hash=body.content_hash,
        )
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Proposal not found")
    except PreviewNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PreviewExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except PreviewAlreadyApplied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PreviewNotApproved, PreviewOwnerMismatch, PermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (PreviewHashMismatch, PreviewError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/deny", response_model=DenyProposalResponse)
def deny_proposal(
    proposal_id: str,
    body: DenyProposalRequest,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Deny a pending proposal."""
    try:
        svc.deny_proposal(proposal_id, reason=body.reason)
        return {"message": "Proposal denied"}
    except KeyError:
        raise HTTPException(status_code=404, detail="Proposal not found")


# ── Tier 4: Audit Log ───────────────────────────────────────────────────────


@router.get("/audit/proposals", response_model=ProposalListResponse)
def get_audit_proposals(
    state: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Get proposal history for audit purposes."""
    return {"proposals": svc.get_audit_proposals(state=state, limit=limit)}


@router.get("/audit/detections", response_model=DetectionListResponse)
def get_detections(
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Run all detectors and return findings."""
    return {"detections": svc.get_detections()}


@router.post("/halt")
def halt_all(
    body: HaltRequest,
    request: Request,
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
    db: DBSession = Depends(get_db),
):
    """Emergency stop via an approved overlord.halt preview (same as chat halt).

    Validate → audit → consume/execute (fail closed on audit failure).
    """
    from backend.services.preview_store import get_preview_store

    try:
        pending = get_preview_store().get(body.preview_id)
        if pending.action_type != "overlord.halt":
            raise PreviewError("Preview is not an overlord.halt preview")
        if pending.state != "approved":
            raise PreviewNotApproved(
                f"Preview is not approved (state={pending.state})"
            )
        if body.content_hash and body.content_hash != pending.content_hash:
            raise PreviewHashMismatch("Preview content hash mismatch")
        if pending.created_by is not None and pending.created_by != getattr(
            admin, "id", None
        ):
            if getattr(admin, "role", None) != "admin":
                raise PreviewOwnerMismatch(
                    "Preview may only be consumed by its creator or an admin"
                )

        AuditService(db).record_required(
            "overlord.halt",
            user=admin,
            ip_address=client_ip(request),
            detail={"preview_id": body.preview_id},
        )
        return svc.execute_halt_preview(
            body.preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
            content_hash=body.content_hash,
        )
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PreviewNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PreviewExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except PreviewAlreadyApplied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (PreviewNotApproved, PreviewOwnerMismatch) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (PreviewHashMismatch, PreviewError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/dispatch/active", response_model=ActiveDispatchListResponse)
def get_active_dispatches(
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Return currently active/dispatched tasks for the situation map."""
    return {"dispatches": svc.get_active_dispatches()}


@router.get("/budget", response_model=BudgetResponse)
def get_budget(
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Return daily budget/cost status for the situation map."""
    return svc.get_budget_status()


@router.get("/audit/notifications", response_model=NotificationStatsSchema)
def get_notification_stats(
    admin=Depends(require_admin),
    svc: OverlordService = Depends(_get_service),
):
    """Get notification buffer stats."""
    return svc.get_notification_stats()
