"""Validate, authorize, time-box, cap, and audit one chat tool call."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass

from backend.services.audit_service import AuditService, AuditWriteError
from backend.services.chat_tools.allowlist import is_call_allowed
from backend.services.chat_tools.constants import (
    MAX_TOTAL_TOOL_TEXT_BYTES,
    TRUNCATION_MARKER,
)
from backend.services.chat_tools.registry import ToolSpec, get_tool
from backend.services.chat_tools.schema import (
    SchemaError,
    parse_arguments,
    validate_against_schema,
)
from backend.services.chat_tools.settings_store import ChatToolsSettings

logger = logging.getLogger(__name__)

UNTRUSTED_PREFIX = "[untrusted tool result]\n"


@dataclass
class ToolCallResult:
    """Outcome of one attempted tool call."""

    name: str
    content: str
    allowed: bool
    outcome: str
    truncated: bool
    latency_ms: int


def hash_arguments(raw) -> str:
    try:
        payload = json.dumps(raw, sort_keys=True, default=str)
    except TypeError:
        payload = str(raw)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def truncate_output(text: str, cap_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= cap_bytes:
        return text, False
    marker = TRUNCATION_MARKER.encode("utf-8")
    keep = max(0, cap_bytes - len(marker))
    clipped = encoded[:keep].decode("utf-8", errors="ignore")
    return clipped + TRUNCATION_MARKER, True


async def execute_tool_call(
    *,
    db,
    user,
    conversation_id: int,
    persona_id: int | None,
    name: str,
    raw_arguments,
    total_bytes_used: int = 0,
    ip_address: str | None = None,
) -> ToolCallResult:
    """Run one tool call. Audit failure refuses the result (fail closed)."""
    started = time.monotonic()
    store = ChatToolsSettings(db)
    allowed, reason = is_call_allowed(store, persona_id, name)
    spec = get_tool(name) if allowed else None
    truncated = False
    outcome = reason
    content = f"Tool '{name}' is not available."
    args_hash = hash_arguments(raw_arguments)

    if allowed and spec is not None:
        content, outcome, truncated = await _run_allowed(spec, raw_arguments)
        remaining = MAX_TOTAL_TOOL_TEXT_BYTES - max(0, total_bytes_used)
        if remaining <= 0:
            content, truncated = TRUNCATION_MARKER.strip(), True
            outcome = "truncated"
        else:
            content, cut = truncate_output(
                content, min(spec.output_cap_bytes, remaining)
            )
            if cut:
                truncated = True
                if outcome == "ok":
                    outcome = "truncated"

    latency_ms = int((time.monotonic() - started) * 1000)
    _audit_or_raise(
        db=db,
        user=user,
        conversation_id=conversation_id,
        name=name,
        args_hash=args_hash,
        allowed=allowed,
        decision="allow" if allowed else "deny",
        latency_ms=latency_ms,
        truncated=truncated,
        outcome=outcome,
        ip_address=ip_address,
    )
    if not allowed:
        return ToolCallResult(
            name=name,
            content=UNTRUSTED_PREFIX + content,
            allowed=False,
            outcome=outcome,
            truncated=False,
            latency_ms=latency_ms,
        )
    return ToolCallResult(
        name=name,
        content=UNTRUSTED_PREFIX + content,
        allowed=True,
        outcome=outcome,
        truncated=truncated,
        latency_ms=latency_ms,
    )


async def _run_allowed(spec: ToolSpec, raw_arguments) -> tuple[str, str, bool]:
    try:
        args = parse_arguments(raw_arguments)
        validate_against_schema(args, spec.parameters)
    except SchemaError as exc:
        return f"Tool argument error: {exc}", "schema_reject", False
    try:
        output = await asyncio.wait_for(
            asyncio.to_thread(spec.handler, args),
            timeout=spec.timeout_seconds,
        )
    except asyncio.TimeoutError:
        return f"Tool '{spec.name}' timed out.", "timeout", False
    except Exception as exc:
        logger.info("chat tool %s failed: %s", spec.name, type(exc).__name__)
        return f"Tool error: {exc}", "error", False
    text = output if isinstance(output, str) else str(output)
    capped, truncated = truncate_output(text, spec.output_cap_bytes)
    return capped, ("truncated" if truncated else "ok"), truncated


def _audit_or_raise(
    *,
    db,
    user,
    conversation_id: int,
    name: str,
    args_hash: str,
    allowed: bool,
    decision: str,
    latency_ms: int,
    truncated: bool,
    outcome: str,
    ip_address: str | None,
) -> None:
    AuditService(db).record_required(
        "chat.tool",
        user=user,
        resource_type="conversation",
        resource_id=conversation_id,
        ip_address=ip_address,
        detail={
            "tool_name": name,
            "args_sha256": args_hash,
            "decision": decision,
            "allowed": allowed,
            "latency_ms": latency_ms,
            "truncated": truncated,
            "outcome": outcome,
        },
    )


# Re-export for callers that need to distinguish audit failure.
__all__ = [
    "AuditWriteError",
    "ToolCallResult",
    "execute_tool_call",
    "hash_arguments",
    "truncate_output",
]
