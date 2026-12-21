"""MCP API router — authenticated tool list/execute with Phase 0 write gates."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from backend.dependencies import get_db
from backend.routers.auth import get_current_user
from backend.services.audit_service import AuditService, AuditWriteError, client_ip
from backend.services.mcp_client import MCPClient
from backend.services.mcp_gate import is_write_tool
from backend.services.preview_store import (
    PreviewAlreadyApplied,
    PreviewError,
    PreviewExpired,
    PreviewHashMismatch,
    PreviewNotApproved,
    PreviewNotFound,
    PreviewOwnerMismatch,
    get_preview_store,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])

ACTION_MCP_EXECUTE = "mcp.execute_tool"


class ExecuteToolRequest(BaseModel):
    name: str = Field(..., min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)
    preview_id: str | None = None
    content_hash: str | None = None


class CreateToolPreviewRequest(BaseModel):
    name: str = Field(..., min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)


class ApproveToolPreviewRequest(BaseModel):
    content_hash: str | None = None


def get_mcp_client() -> MCPClient:
    return MCPClient()


@router.get("/tools")
async def list_tools(
    user=Depends(get_current_user),
    client: MCPClient = Depends(get_mcp_client),
):
    """List MCP tools (authenticated)."""
    tools = await client.list_tools()
    return {"tools": tools}


@router.post("/tools/preview")
async def create_tool_preview(
    body: CreateToolPreviewRequest,
    request: Request,
    user=Depends(get_current_user),
    db: DBSession = Depends(get_db),
    client: MCPClient = Depends(get_mcp_client),
):
    """Freeze an MCP write-tool invocation (state=created; must approve next)."""
    tools = await client.list_tools()
    meta = next((t for t in tools if t.get("name") == body.name), {}) or {}
    if not is_write_tool(body.name, meta):
        raise HTTPException(
            status_code=400,
            detail="Read tools do not require a preview; call execute directly",
        )
    payload = {"name": body.name, "args": body.args}
    store = get_preview_store()
    preview = store.create(
        ACTION_MCP_EXECUTE,
        payload,
        created_by=getattr(user, "id", None),
        created_by_role=getattr(user, "role", None),
    )
    try:
        AuditService(db).record_required(
            "mcp.preview_create",
            user=user,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview.preview_id,
                "content_hash": preview.content_hash,
                "tool": body.name,
                "state": preview.state,
            },
        )
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "preview_id": preview.preview_id,
        "content_hash": preview.content_hash,
        "action_type": preview.action_type,
        "payload": preview.payload,
        "expires_at": preview.expires_at.isoformat(),
        "state": preview.state,
        "created_by": preview.created_by,
    }


@router.post("/tools/previews/{preview_id}/approve")
async def approve_tool_preview(
    preview_id: str,
    body: ApproveToolPreviewRequest,
    request: Request,
    user=Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Explicit approve: created → approved (required before write execute)."""
    store = get_preview_store()
    try:
        preview = store.approve(
            preview_id,
            actor_id=getattr(user, "id", None),
            actor_role=getattr(user, "role", None),
            expected_hash=body.content_hash,
        )
        AuditService(db).record_required(
            "mcp.preview_approve",
            user=user,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview_id,
                "content_hash": preview.content_hash,
                "state": preview.state,
            },
        )
    except AuditWriteError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PreviewNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PreviewExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except PreviewAlreadyApplied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PreviewOwnerMismatch as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (PreviewHashMismatch, PreviewError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return preview.to_dict()


@router.post("/tools/execute")
async def execute_tool(  # noqa: C901
    body: ExecuteToolRequest,
    request: Request,
    user=Depends(get_current_user),
    db: DBSession = Depends(get_db),
    client: MCPClient = Depends(get_mcp_client),
):
    """Execute an MCP tool.

    Reads require authentication only. Writes require an *approved* preview id
    owned by the caller (or an admin), matching name/args exactly.
    """
    audit = AuditService(db)
    ip = client_ip(request)
    tools = await client.list_tools()
    meta = next((t for t in tools if t.get("name") == body.name), {}) or {}
    write = is_write_tool(body.name, meta)

    if write:
        if not body.preview_id:
            try:
                audit.record_required(
                    "mcp.execute_denied",
                    user=user,
                    ip_address=ip,
                    detail={"tool": body.name, "reason": "preview_required"},
                )
            except AuditWriteError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            raise HTTPException(
                status_code=403,
                detail="Write tools require an approved preview_id",
            )
        store = get_preview_store()
        try:
            # Validate before audit so a failed audit never consumes/executes.
            pending = store.get(body.preview_id)
            if pending.state != "approved":
                raise PreviewNotApproved(
                    f"Preview is not approved (state={pending.state})"
                )
            if body.content_hash and body.content_hash != pending.content_hash:
                raise PreviewHashMismatch("Preview content hash mismatch")
            frozen_name = pending.payload.get("name")
            frozen_args = pending.payload.get("args") or {}
            if frozen_name != body.name or frozen_args != (body.args or {}):
                raise PreviewError(
                    "Request does not match the approved preview payload"
                )

            audit.record_required(
                "mcp.execute_tool",
                user=user,
                ip_address=ip,
                detail={
                    "tool": body.name,
                    "write": True,
                    "preview_id": body.preview_id,
                },
            )
            store.consume(
                body.preview_id,
                actor_id=getattr(user, "id", None),
                actor_role=getattr(user, "role", None),
                expected_action_type=ACTION_MCP_EXECUTE,
                expected_hash=body.content_hash,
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
        except (PreviewHashMismatch, PreviewError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        try:
            audit.record_required(
                "mcp.execute_tool",
                user=user,
                ip_address=ip,
                detail={"tool": body.name, "write": False, "preview_id": None},
            )
        except AuditWriteError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    result = await client.execute_tool(body.name, body.args)
    if result is None:
        raise HTTPException(status_code=503, detail="MCP tool execution failed")
    return {"result": result}
