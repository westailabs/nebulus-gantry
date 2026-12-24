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

# Keys are matched after stripping non-alphanumerics (file.path → filepath).
_PATH_ARG_KEYS = frozenset(
    {
        "path", "paths", "file", "filename", "filepath", "pathname", "name",
        "target", "uri", "url",
        "dir", "directory", "folder", "source", "root", "cwd", "workdir",
        "glob", "pattern", "location",
        "src", "dst", "dest", "destination", "input", "output", "repo",
        "base", "include", "exclude", "from", "to", "saveto",
    }
)
_PATH_ARG_SUFFIXES = (
    "path", "paths", "file", "filepath", "filename", "pathname",
    "uri", "url",
    "dir", "directory", "folder", "root", "cwd", "glob", "pattern",
    "location", "source", "src", "dst", "dest", "destination",
    "input", "output", "repo", "name", "base", "include", "exclude",
    "from", "to", "saveto",
)
# Keys that look path-like but are not on the allowlist are denied by default.
_PATHISH_KEY_RE = re.compile(
    r"(?:path|paths|file|filepath|filename|pathname|name|uri|url|dir|"
    r"directory|folder|root|cwd|workdir|glob|pattern|location|source|src|dst|"
    r"dest|destination|input|output|repo|base|include|exclude|from|to|saveto)s?$",
    re.IGNORECASE,
)
_MAX_DECODE_ROUNDS = 8
_DRIVE_RE = re.compile(r"^[a-z]:")
_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.\-]*):(?://)?", re.IGNORECASE)
_ZERO_WIDTH_CHARS = (
    "\u200b", "\u200c", "\u200d", "\ufeff", "\u2060", "\u180e",
    "\u200e", "\u200f", "\u00ad",
)
# Tilde lookalikes (R3-2 / Lookout R4-2) — refuse as home-relative.
# Include forms that survive NFKC and forms that NFKC to ASCII '~'.
_TILDE_LOOKALIKES = (
    "~",
    "\u02d8",  # ˘ BREVE
    "\u02dc",  # ˜ SMALL TILDE
    "\u2053",  # ⁓ SWUNG DASH
    "\u223c",  # ∼ TILDE OPERATOR
    "\u223d",  # ∽ REVERSED TILDE
    "\u301c",  # 〜 WAVE DASH
    "\uff5e",  # ～ FULLWIDTH TILDE (NFKC → ~)
    "\u02f7",  # ˷ MODIFIER LETTER LOW TILDE
)
_COMBINING_TILDES = ("\u0303", "\u0306", "\u0334", "\u033e")
_PATH_LIKE_VALUE_RE = re.compile(
    r"(?:^~)|(?:[/\\])|(?:\.\.)|(?:^[a-zA-Z]:)|(?:^\.{1,2}$)"
)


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


def _normalize_arg_key(key: str) -> str:
    """Casefold and strip non-alphanumerics so ``file.path`` / ``pAth`` match.

    Zero-width / format chars in keys are stripped before matching (R3-2).
    """
    raw = str(key)
    for ch in _ZERO_WIDTH_CHARS:
        raw = raw.replace(ch, "")
    cleaned_chars: list[str] = []
    for ch in raw:
        if unicodedata.category(ch) in ("Cf", "Cc"):
            continue
        cleaned_chars.append(ch)
    raw = "".join(cleaned_chars)
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    # Drop every non-alphanumeric so ``file.path`` / ``file path`` → ``filepath``.
    return re.sub(r"[^a-z0-9]+", "", spaced.casefold())


def _is_path_arg_key(key: str) -> bool:
    lowered = _normalize_arg_key(key)
    if not lowered:
        return False
    if lowered in _PATH_ARG_KEYS or any(
        lowered.endswith(suf) and len(lowered) > len(suf) for suf in _PATH_ARG_SUFFIXES
    ) or lowered in _PATH_ARG_SUFFIXES:
        return True
    # Deny unknown path-like keys by default (P20-4 / R3-2).
    if _PATHISH_KEY_RE.search(lowered):
        raise ValueError(f"Unrecognized path-like argument key {key!r} refused")
    return False


def _strip_invisible(text: str) -> str:
    for ch in _ZERO_WIDTH_CHARS:
        text = text.replace(ch, "")
    cleaned: list[str] = []
    for ch in text:
        if unicodedata.category(ch) in ("Cf", "Cc"):
            continue
        cleaned.append(ch)
    return "".join(cleaned)


def _normalize_pathish(raw: str) -> str:
    """Percent-decode until stable, then NFKC (Lookout R4-2).

    Raises ValueError on nested-encoding bombs, NULs, invisible/format chars,
    or other control characters. Does not strip lookalikes — callers decide.
    """
    if "\x00" in raw:
        raise ValueError("Invalid path")
    text = raw
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = unquote(text)
        nfkc = unicodedata.normalize("NFKC", decoded)
        if nfkc == text:
            break
        text = nfkc
    else:
        raise ValueError("Invalid path encoding")
    text = unicodedata.normalize("NFKC", text)
    stripped = _strip_invisible(text)
    if stripped != text:
        # Invisible / format chars are a bypass attempt — refuse, do not silently strip.
        raise ValueError("Invalid path")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError("Invalid path")
    return text.replace("\\", "/")


def _decode_path_value(raw: str) -> str:
    """Percent-decode (including nested encodings) and normalize a path-ish arg."""
    return _normalize_pathish(raw)


def _looks_path_like_value(text: str) -> bool:
    """True when a free-form string should be treated as a path argument.

    ``text`` should already be normalized (NFKC + percent-decoded) when possible;
    raw values are also accepted for key-side heuristics.
    """
    s = text.strip()
    if not s:
        return False
    if _segment_has_tilde(s) or any(t in s for t in _TILDE_LOOKALIKES):
        return True
    return bool(_PATH_LIKE_VALUE_RE.search(s))


def _segment_has_tilde(seg: str) -> bool:
    """True when a path segment is home-relative via ``~`` or a lookalike."""
    trimmed = seg.strip()
    if not trimmed:
        return False
    if any(trimmed.startswith(t) for t in _TILDE_LOOKALIKES):
        return True
    if any(t in trimmed for t in _TILDE_LOOKALIKES):
        return True
    if any(mark in trimmed for mark in _COMBINING_TILDES):
        return True
    return False


def _is_home_relative(text: str) -> bool:
    """True for ``~`` / tilde-lookalike home paths (before or after NFKC)."""
    s = text.lstrip()
    if _segment_has_tilde(s.split("/")[0] if s else s):
        return True
    if s[:1] == "~":
        return True
    return False


def _assert_traversal_and_home(text: str) -> None:
    """Refuse home-relative and ``..`` traversal on every string (Lookout R4-2 / R5-5)."""
    if _is_home_relative(text):
        raise ValueError("Home-relative paths (~) rejected for MCP reads")
    scheme = _SCHEME_RE.match(text)
    check = text
    if scheme and scheme.group(1).lower() == "file":
        check = text[scheme.end():]
        if not check.startswith("/"):
            check = "/" + check
        if _is_home_relative(check):
            raise ValueError("Home-relative paths (~) rejected for MCP reads")
    for seg in check.split("/"):
        _assert_segment_safe(seg)
        if _segment_has_tilde(seg):
            raise ValueError("Home-relative paths (~) rejected for MCP reads")


def _mcp_read_roots() -> list:
    from pathlib import Path

    from backend.config import settings

    roots: list = []
    for raw in settings.mcp_read_roots or []:
        text = str(raw).strip()
        if not text or text == "/" or not text.startswith("/"):
            raise ValueError(
                f"Invalid MCP read root {raw!r}: roots must be absolute "
                "paths other than '/'"
            )
        if text.startswith(".") or "/../" in f"/{text}/" or text.endswith("/.."):
            raise ValueError(f"Relative MCP read root {raw!r} refused")
        roots.append(Path(text).resolve())
    return roots


def _assert_realpath_in_roots(candidate: str) -> None:
    """Require configured roots and that realpath stays under one of them.

    Empty ``GANTRY_MCP_READ_ROOTS`` fails closed (Lookout P20-4). Symlink
    components are refused via ``lstat`` before ``resolve``.
    """
    from pathlib import Path

    roots = _mcp_read_roots()
    if not roots:
        raise ValueError(
            "MCP read roots are not configured (GANTRY_MCP_READ_ROOTS); "
            "path arguments are refused"
        )
    path = Path(candidate)
    if not path.is_absolute():
        path = roots[0] / path
    # Refuse if any existing path component is a symlink (even before resolve).
    probe = Path(path.as_posix())
    parts = probe.parts
    accum = Path(parts[0]) if parts else Path(".")
    for part in parts[1:]:
        accum = accum / part
        try:
            if accum.is_symlink():
                raise ValueError("Symlink paths rejected for MCP reads")
        except OSError as exc:
            raise ValueError("Invalid path") from exc
    try:
        real = path.resolve(strict=False)
    except OSError as exc:
        raise ValueError("Invalid path") from exc
    if real.is_symlink():
        raise ValueError("Symlink paths rejected for MCP reads")
    for root in roots:
        try:
            real.relative_to(root)
            return
        except ValueError:
            continue
    raise ValueError("Path escapes allowed MCP read roots")


def _assert_one_path_safe(raw: str) -> None:
    text = _normalize_pathish(raw).strip()
    _assert_traversal_and_home(text)
    scheme = _SCHEME_RE.match(text)
    if scheme:
        scheme_name = scheme.group(1).lower()
        if scheme_name != "file":
            # Non-file URIs (http/https/…) are refused for MCP path args (P20-4).
            raise ValueError("Non-file URIs rejected for MCP reads")
        text = text[scheme.end():]
        # ``file:/etc/x`` and ``file:///etc/x`` are both absolute.
        if not text.startswith("/"):
            text = "/" + text
        _assert_traversal_and_home(text)
    for seg in text.split("/"):
        _assert_segment_safe(seg)
    # Absolute, drive, or relative — always confine via roots (fail closed).
    if text.startswith("/") or _DRIVE_RE.match(text.lower()) or text:
        _assert_realpath_in_roots(text)


def _assert_segment_safe(seg: str) -> None:
    trimmed = seg.strip()
    # ``..;`` / ``..%00`` style — any segment that begins with ``..`` is traversal.
    if trimmed == ".." or trimmed.startswith(".."):
        raise ValueError("Path traversal rejected")
    # Windows ignores trailing dots/spaces, so ``...`` / ``.. `` resolve to ``..``.
    if len(trimmed) >= 2 and not trimmed.strip("."):
        raise ValueError("Path traversal rejected")
    if _segment_has_tilde(trimmed):
        raise ValueError("Home-relative paths (~) rejected for MCP reads")


def _walk_path_args(value: Any, *, in_path_key: bool) -> None:
    if isinstance(value, dict):
        # Dicts nested under a path key: every string leaf is a path (R3-2).
        for key, child in value.items():
            child_is_path = in_path_key or _is_path_arg_key(key)
            _walk_path_args(child, in_path_key=child_is_path)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _walk_path_args(child, in_path_key=in_path_key)
    elif value is not None:
        raw = str(value)
        # Lookout R4-2 / R5-5: catch tilde lookalikes on the raw value (some NFKC
        # away), including later path segments, then normalize every string.
        raw_stripped = raw.strip()
        if _is_home_relative(raw_stripped) or any(
            _segment_has_tilde(seg) for seg in raw_stripped.replace("\\", "/").split("/")
        ):
            raise ValueError("Home-relative paths (~) rejected for MCP reads")
        try:
            normalized = _normalize_pathish(raw).strip()
        except ValueError:
            # Control / invisible / encoding bombs are always refused.
            raise
        _assert_traversal_and_home(normalized)
        if in_path_key or _looks_path_like_value(normalized) or _looks_path_like_value(raw):
            _assert_one_path_safe(raw)


def assert_mcp_read_path_safe(args: dict[str, Any] | None) -> None:
    """Reject path-traversal, absolute escapes, non-file URIs, and invisible chars.

    Every string value is percent-decoded until stable and NFKC-normalized before
    traversal / home checks (Lookout R4-2), including under unknown keys.
    Path-like keys are matched after stripping non-alphanumerics; unrecognized
    path-like keys are denied. Path-like (or percent-encoded path-like) values
    are fully confined under ``GANTRY_MCP_READ_ROOTS``. Non-file URIs are refused.
    Empty roots fail closed.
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
