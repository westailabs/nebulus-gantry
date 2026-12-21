"""MCP API router — authenticated tool list/execute with Phase 0 write gates."""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from backend.dependencies import get_db
from backend.routers.admin import require_admin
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

_PATH_ARG_KEYS = frozenset(
    {
        "path", "file", "filename", "filepath", "target", "uri",
        "dir", "directory", "folder",
    }
)
_PATH_ARG_SUFFIXES = (
    "_path", "_file", "_filepath", "_filename", "_uri",
    "_dir", "_directory", "_folder",
)
_MAX_DECODE_ROUNDS = 8
_DRIVE_RE = re.compile(r"^[a-z]:")
_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.\-]*):(?://)?", re.IGNORECASE)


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


def _is_path_arg_key(key: str) -> bool:
    lowered = str(key).strip().lower()
    return lowered in _PATH_ARG_KEYS or lowered.endswith(_PATH_ARG_SUFFIXES)


def _decode_path_value(raw: str) -> str:
    """Percent-decode (including nested encodings) and normalize a path-ish arg."""
    if "\x00" in raw:
        raise ValueError("Invalid path")
    text = raw
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    else:
        raise ValueError("Invalid path encoding")
    text = unicodedata.normalize("NFKC", text)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError("Invalid path")
    return text.replace("\\", "/")


def _assert_one_path_safe(raw: str) -> None:
    text = _decode_path_value(raw).strip()
    scheme = _SCHEME_RE.match(text)
    if scheme and scheme.group(1).lower() == "file":
        text = text[scheme.end():]
        # ``file:/etc/x`` and ``file:///etc/x`` are both absolute.
        if not text.startswith("/"):
            text = "/" + text
    elif scheme and "://" in text[: scheme.end()]:
        # Non-file URI: only the path part is meaningful for traversal.
        text = text[scheme.end():].split("?", 1)[0].split("#", 1)[0]
        for seg in text.split("/"):
            _assert_segment_safe(seg)
        return
    if text.startswith("~") or text.startswith("/") or _DRIVE_RE.match(text.lower()):
        raise ValueError("Absolute paths rejected for MCP reads (Phase 0)")
    for seg in text.split("/"):
        _assert_segment_safe(seg)


def _assert_segment_safe(seg: str) -> None:
    trimmed = seg.strip()
    if trimmed == "..":
        raise ValueError("Path traversal rejected")
    # Windows ignores trailing dots/spaces, so ``...`` / ``.. `` resolve to ``..``.
    if len(trimmed) >= 2 and not trimmed.strip("."):
        raise ValueError("Path traversal rejected")
    if trimmed.startswith("~"):
        raise ValueError("Absolute paths rejected for MCP reads (Phase 0)")


def _walk_path_args(value: Any, *, in_path_key: bool) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _walk_path_args(child, in_path_key=_is_path_arg_key(key))
    elif isinstance(value, (list, tuple)):
        for child in value:
            _walk_path_args(child, in_path_key=in_path_key)
    elif in_path_key and value is not None:
        _assert_one_path_safe(str(value))


def assert_mcp_read_path_safe(args: dict[str, Any] | None) -> None:
    """Reject path-traversal and absolute paths on MCP read tool args.

    Phase 0 cheap confinement: Gantry does not know the MCP server's roots,
    so absolute paths are refused and ``..`` segments are rejected. Values are
    percent-decoded (repeatedly), NFKC-normalized and backslash-normalized
    before checks. Path-like keys are the known set plus any key ending in
    ``_path`` / ``_file`` / ``_filepath`` / ``_filename`` / ``_uri`` (and
    dir/folder variants), including inside nested dicts and lists. Deeper root
    confinement is a Phase 1 follow-up once roots are advertised.
    """
    _walk_path_args(args or {}, in_path_key=False)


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
    admin=Depends(require_admin),
    db: DBSession = Depends(get_db),
    client: MCPClient = Depends(get_mcp_client),
):
    """Freeze an MCP write-tool invocation (admin only; must approve next)."""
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
        created_by=getattr(admin, "id", None),
        created_by_role=getattr(admin, "role", None),
    )
    try:
        AuditService(db).record_required(
            "mcp.preview_create",
            user=admin,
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
    admin=Depends(require_admin),
    db: DBSession = Depends(get_db),
):
    """Explicit approve: created → approved (admin only; audit before state)."""
    store = get_preview_store()
    try:
        store.validate_for_approve(
            preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
            expected_hash=body.content_hash,
        )
        pending = store.get(preview_id)
        AuditService(db).record_required(
            "mcp.preview_approve",
            user=admin,
            ip_address=client_ip(request),
            detail={
                "preview_id": preview_id,
                "content_hash": pending.content_hash,
                "state": "approved",
            },
        )
        preview = store.approve(
            preview_id,
            actor_id=getattr(admin, "id", None),
            actor_role=getattr(admin, "role", None),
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

    Reads require authentication only (path traversal / absolute paths rejected).
    Writes require an *admin* with an approved owned preview id matching
    name/args exactly.
    """
    audit = AuditService(db)
    ip = client_ip(request)
    tools = await client.list_tools()
    meta = next((t for t in tools if t.get("name") == body.name), {}) or {}
    write = is_write_tool(body.name, meta)

    if write:
        if getattr(user, "role", None) != "admin":
            raise HTTPException(
                status_code=403,
                detail="MCP write tools require admin",
            )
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
            assert_mcp_read_path_safe(body.args)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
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
