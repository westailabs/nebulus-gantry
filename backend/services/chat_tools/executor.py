"""Validate, authorize, time-box, cap, and audit one chat tool call."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass

from backend.config import settings
from backend.services.audit_service import AuditService, AuditWriteError
from backend.services.chat_tools.allowlist import is_call_allowed
from backend.services.chat_tools.arithmetic import ArithmeticError
from backend.services.chat_tools.constants import (
    DEFAULT_OUTPUT_CAP_BYTES,
    GENERIC_TOOL_ERROR,
    MAX_TOTAL_TOOL_TEXT_BYTES,
    TOOL_CALL_CAPPED,
    TOOL_CALL_MALFORMED,
    TOOL_UNAVAILABLE,
    TRUNCATION_MARKER,
)
from backend.services.chat_tools.registry import REGISTRY, ToolSpec, get_tool
from backend.services.chat_tools.schema import (
    SchemaError,
    parse_arguments,
    validate_against_schema,
)
from backend.services.chat_tools.settings_store import ChatToolsSettings

logger = logging.getLogger(__name__)

UNTRUSTED_PREFIX = "[untrusted tool result]\n"
_ARGS_KEY_INFO = b"gantry-chat-tools-args-v1"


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
    """Return a keyed HMAC of the tool arguments for the audit row."""
    return hmac.new(
        _args_subkey(),
        _canonical_args_bytes(raw),
        hashlib.sha256,
    ).hexdigest()


def _args_subkey() -> bytes:
    secret = settings.secret_key
    secret_bytes = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    return hmac.new(secret_bytes, _ARGS_KEY_INFO, hashlib.sha256).digest()


def _canonical_args_bytes(raw) -> bytes:
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return raw.encode("utf-8")
    try:
        return json.dumps(
            parsed,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        text = raw if isinstance(raw, str) else str(raw)
        return text.encode("utf-8")


def truncate_output(text: str, cap_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= cap_bytes:
        return text, False
    marker = TRUNCATION_MARKER.encode("utf-8")
    keep = max(0, cap_bytes - len(marker))
    clipped = encoded[:keep].decode("utf-8", errors="ignore")
    return clipped + TRUNCATION_MARKER, True


def audit_tool_name(name: object) -> str:
    """Store a registered tool name, or only the length of any other name."""
    text = name if isinstance(name, str) else ""
    if text in REGISTRY:
        return text
    return f"unknown len={len(text)}"


def cap_model_text(text: str, total_bytes_used: int = 0) -> tuple[str, bool]:
    remaining = MAX_TOTAL_TOOL_TEXT_BYTES - max(0, total_bytes_used)
    cap = DEFAULT_OUTPUT_CAP_BYTES if remaining <= 0 else min(
        DEFAULT_OUTPUT_CAP_BYTES, remaining
    )
    if remaining <= 0:
        return TRUNCATION_MARKER.strip(), True
    return truncate_output(text, cap)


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
    content = TOOL_UNAVAILABLE
    args_hash = hash_arguments(raw_arguments)

    if allowed and spec is not None:
        content, outcome, truncated = await _run_allowed(spec, raw_arguments)

    content, cut = cap_model_text(content, total_bytes_used)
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
    return ToolCallResult(
        name=audit_tool_name(name),
        content=UNTRUSTED_PREFIX + content,
        allowed=allowed,
        outcome=outcome,
        truncated=truncated,
        latency_ms=latency_ms,
    )


async def deny_tool_call(
    *,
    db,
    user,
    conversation_id: int,
    name: object,
    raw_arguments,
    outcome: str,
    message: str,
    total_bytes_used: int = 0,
    ip_address: str | None = None,
) -> ToolCallResult:
    """Audit a refused call without running a handler."""
    started = time.monotonic()
    content, truncated = cap_model_text(message, total_bytes_used)
    latency_ms = int((time.monotonic() - started) * 1000)
    _audit_or_raise(
        db=db,
        user=user,
        conversation_id=conversation_id,
        name=name,
        args_hash=hash_arguments(raw_arguments),
        allowed=False,
        decision="deny",
        latency_ms=latency_ms,
        truncated=truncated,
        outcome=outcome,
        ip_address=ip_address,
    )
    return ToolCallResult(
        name=audit_tool_name(name),
        content=UNTRUSTED_PREFIX + content,
        allowed=False,
        outcome=outcome,
        truncated=truncated,
        latency_ms=latency_ms,
    )


async def audit_dropped_calls(
    *,
    db,
    user,
    conversation_id: int,
    dropped_count: int,
    ip_address: str | None = None,
) -> None:
    """Write one summary audit row for calls dropped by the round/turn cap."""
    AuditService(db).record_required(
        "chat.tool",
        user=user,
        resource_type="conversation",
        resource_id=conversation_id,
        ip_address=ip_address,
        detail={
            "tool_name": "",
            "args_sha256": hash_arguments({"dropped_count": dropped_count}),
            "decision": "deny",
            "allowed": False,
            "latency_ms": 0,
            "truncated": False,
            "outcome": "call_cap",
            "dropped_count": dropped_count,
        },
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
    except ArithmeticError as exc:
        return str(exc) or GENERIC_TOOL_ERROR, "error", False
    except Exception as exc:
        logger.info("chat tool %s failed: %s", spec.name, type(exc).__name__)
        return GENERIC_TOOL_ERROR, "error", False
    text = output if isinstance(output, str) else str(output)
    capped, truncated = truncate_output(text, spec.output_cap_bytes)
    return capped, ("truncated" if truncated else "ok"), truncated


def _audit_or_raise(
    *,
    db,
    user,
    conversation_id: int,
    name: object,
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
            "tool_name": audit_tool_name(name),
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
    "TOOL_CALL_CAPPED",
    "TOOL_CALL_MALFORMED",
    "ToolCallResult",
    "audit_dropped_calls",
    "audit_tool_name",
    "deny_tool_call",
    "execute_tool_call",
    "hash_arguments",
    "truncate_output",
]
