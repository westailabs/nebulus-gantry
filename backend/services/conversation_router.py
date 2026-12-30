"""Conversation router — intent classification and worker routing.

Sits between the chat endpoint and the dispatch engine. Classifies user
intent, selects the appropriate worker, and assembles streaming responses
as DispatchEvent objects.
"""
from __future__ import annotations

import json
import logging
import re
from typing import AsyncGenerator

import httpx

from backend.platform import get_llm_base_url, get_default_model
from backend.schemas.dispatch import (
    DispatchEvent,
    DispatchRequest,
    content_event,
    error_event,
    result_event,
    status_event,
    thinking_event,
)

logger = logging.getLogger(__name__)

# Gated dispatch never honours the client-supplied ``context.trust_level``.
SERVER_TRUST_LEVEL = "standard"


# ── Intent Classification ────────────────────────────────────────────────────

# Pattern-based intent classification (no LLM call needed for obvious cases)
_STATUS_PATTERNS = re.compile(
    r"\b(what.?s running|show status|active agents?|overlord status|show dispatches?)\b",
    re.IGNORECASE,
)
_HALT_PATTERNS = re.compile(
    r"\b(stop everything|halt|kill all|emergency stop|abort)\b",
    re.IGNORECASE,
)
_DISPATCH_PATTERNS = re.compile(
    r"\b(build|implement|create|deploy|run tests?|refactor|fix bug|add feature)\b.*\b(for|in|on|to)\b",
    re.IGNORECASE,
)


class Intent:
    """Classified user intent."""

    QUESTION = "question"
    STATUS_QUERY = "status_query"
    DISPATCH_COMMAND = "dispatch_command"
    HALT_COMMAND = "halt_command"


def classify_intent(message: str) -> str:
    """Classify the user's message into an intent category.

    Uses pattern matching for obvious commands, defaults to QUESTION
    for everything else (fast path to LLM).

    Args:
        message: The raw user message text.

    Returns:
        One of the Intent constants.
    """
    text = message.strip()
    if _HALT_PATTERNS.search(text):
        return Intent.HALT_COMMAND
    if _STATUS_PATTERNS.search(text):
        return Intent.STATUS_QUERY
    if _DISPATCH_PATTERNS.search(text):
        return Intent.DISPATCH_COMMAND
    return Intent.QUESTION


# ── Worker Selection ─────────────────────────────────────────────────────────


def select_worker_for_question(message: str, role: str = "default") -> str:
    """Select the best worker for a question based on content heuristics.

    Args:
        message: The user message.
        role: "pm" routes to strategy-oriented workers.

    Returns:
        Worker identifier: "claude", "gemini", or "local".
    """
    lower = message.lower()

    # PM role biases toward Gemini for strategy
    if role == "pm":
        return "gemini"

    # Code-related keywords → Claude
    code_keywords = [
        "code", "function", "class", "error", "bug", "implement",
        "refactor", "debug", "test", "import", "module", "api",
        "traceback", "exception", "syntax",
    ]
    if any(kw in lower for kw in code_keywords):
        return "claude"

    # Planning/strategy keywords → Gemini
    strategy_keywords = [
        "plan", "prioritize", "strategy", "roadmap", "architecture",
        "design", "trade-off", "tradeoff", "compare", "evaluate",
        "decision", "next steps",
    ]
    if any(kw in lower for kw in strategy_keywords):
        return "gemini"

    # Default: local LLM (fastest, cheapest)
    return "local"


# ── Conversation Router ──────────────────────────────────────────────────────


class ConversationRouter:
    """Routes chat messages through Overlord's dispatch layer.

    Handles intent classification, worker selection, governance checks,
    and streaming response assembly.
    """

    def __init__(self) -> None:
        self._llm_base_url = get_llm_base_url()

    async def route_message(
        self, request: DispatchRequest, *, actor=None
    ) -> AsyncGenerator[DispatchEvent, None]:
        """Route a user message and yield DispatchEvent objects.

        This is the main entry point for the dispatch endpoint.

        Args:
            request: The incoming dispatch request.
            actor: Authenticated user (id/role) for preview ownership checks.

        Yields:
            DispatchEvent objects for the SSE stream.
        """
        intent = classify_intent(request.user_message)

        yield thinking_event(f"Intent: {intent}")

        if intent == Intent.HALT_COMMAND:
            async for event in self._handle_halt(request, actor=actor):
                yield event
        elif intent == Intent.STATUS_QUERY:
            async for event in self._handle_status():
                yield event
        elif intent == Intent.DISPATCH_COMMAND:
            async for event in self._handle_dispatch(request, actor=actor):
                yield event
        else:
            async for event in self._handle_question(request):
                yield event

    async def _handle_question(  # noqa: C901
        self, request: DispatchRequest
    ) -> AsyncGenerator[DispatchEvent, None]:
        """Route a question to the best available LLM worker.

        Streams tokens back as content events.
        """
        worker = select_worker_for_question(
            request.user_message, request.role
        )
        yield thinking_event(f"Routing to {worker} worker")

        # Build messages for the LLM
        messages = []

        # Add system prompt
        system_content = (
            "You are Nebulus Overlord, the AI orchestrator for the Nebulus ecosystem."
        )
        if request.role == "pm":
            system_content += (
                "\n\nYou are operating in Project Manager mode. "
                "Prioritize: sequencing, dependency analysis, risk assessment, "
                "business alignment. "
                "Deprioritize: code generation, implementation details."
            )
        messages.append({"role": "system", "content": system_content})

        # Add conversation history
        for msg in request.conversation_history:
            messages.append({
                "role": msg.get("role", "user"),
                "content": msg.get("content", ""),
            })

        # Add current message
        messages.append({"role": "user", "content": request.user_message})

        # Stream from LLM
        tokens_used = 0
        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                async with client.stream(
                    "POST",
                    f"{self._llm_base_url}/v1/chat/completions",
                    json={
                        "model": get_default_model(),
                        "messages": messages,
                        "stream": True,
                    },
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if line.startswith("data: "):
                            data = line[6:]
                            if data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data)
                                # Track usage
                                if "usage" in chunk and chunk["usage"]:
                                    tokens_used = chunk["usage"].get(
                                        "total_tokens", 0
                                    )
                                delta = (
                                    chunk.get("choices", [{}])[0]
                                    .get("delta", {})
                                    .get("content")
                                )
                                if delta:
                                    yield content_event(delta, source=worker)
                            except json.JSONDecodeError:
                                continue
            except httpx.HTTPStatusError as e:
                yield error_event(
                    f"LLM service returned {e.response.status_code}"
                )
                return
            except httpx.ConnectError:
                yield error_event(
                    "Could not connect to LLM service. Is it running?"
                )
                return
            except Exception as e:
                yield error_event(str(e))
                return

        # Final result event with metadata
        yield result_event(
            "",
            source=worker,
            tokens_used=tokens_used,
            worker=worker,
            intent=Intent.QUESTION,
        )

    async def _handle_status(
        self,
    ) -> AsyncGenerator[DispatchEvent, None]:
        """Handle a status query by returning Overlord state."""
        try:
            from backend.services.overlord_service import get_overlord_service

            svc = get_overlord_service()
            dashboard = svc.get_dashboard()

            # Format a human-readable status
            lines = ["**Ecosystem Status**\n"]
            for proj in dashboard.get("projects", []):
                name = proj.get("name", "?")
                branch = proj.get("git", {}).get("branch", "?")
                clean = (
                    "clean" if proj.get("git", {}).get("clean", True) else "dirty"
                )
                issues = proj.get("issues", [])
                status_icon = "+" if not issues else "!"
                lines.append(f"  {status_icon} **{name}** ({branch}, {clean})")
                for issue in issues[:2]:
                    lines.append(f"    - {issue}")

            daemon = dashboard.get("daemon", {})
            if daemon.get("running"):
                lines.append(f"\nDaemon: running (PID {daemon.get('pid')})")
            else:
                lines.append("\nDaemon: not running")

            yield content_event("\n".join(lines), source="overlord")
            yield result_event("", source="overlord", intent=Intent.STATUS_QUERY)

        except Exception as e:
            logger.warning("Overlord status unavailable: %s", e)
            yield error_event(f"Overlord unavailable: {e}")

    async def _handle_halt(
        self, request: DispatchRequest, *, actor=None
    ) -> AsyncGenerator[DispatchEvent, None]:
        """Handle a halt command — requires an approved owned preview (Phase 0)."""
        if not request.preview_id:
            yield error_event(
                "Halt requires an approved preview_id "
                "(Phase 0 write gate)"
            )
            return
        try:
            from backend.services.overlord_service import get_overlord_service
            from backend.services.preview_store import get_preview_store

            actor_id = getattr(actor, "id", None)
            actor_role = getattr(actor, "role", None)
            preview = get_preview_store().consume(
                request.preview_id,
                actor_id=actor_id,
                actor_role=actor_role,
                expected_action_type="overlord.halt",
                expected_hash=request.content_hash,
            )
            svc = get_overlord_service()
            halt_result = svc.halt_all()
            msg = halt_result.get("message", "Halt executed")
            yield status_event(msg, preview_id=preview.preview_id)
            yield result_event(
                msg,
                source="overlord",
                intent=Intent.HALT_COMMAND,
                preview_id=preview.preview_id,
            )
        except Exception as e:
            logger.warning("Halt failed: %s", e)
            yield error_event(f"Halt failed: {e}")

    async def _handle_dispatch(
        self, request: DispatchRequest, *, actor=None
    ) -> AsyncGenerator[DispatchEvent, None]:
        """Handle a dispatch command via the real Dispatcher with governance.

        Phase 0: requires an approved owned preview_id; executes ONLY the
        frozen preview payload (never the live chat message text).
        """
        if not request.preview_id:
            yield error_event(
                "Dispatch requires an approved preview_id "
                "(Phase 0 write gate)"
            )
            return
        try:
            from backend.services.overlord_service import get_overlord_service
            from backend.services.preview_store import get_preview_store

            store = get_preview_store()
            pending = store.get(request.preview_id)
            if pending.action_type != "overlord.dispatch":
                yield error_event("Preview is not an overlord.dispatch preview")
                return
            if request.content_hash and request.content_hash != pending.content_hash:
                yield error_event("Preview content hash mismatch")
                return

            frozen_task = pending.payload.get("task")
            if not frozen_task:
                yield error_event("Frozen preview payload has no task")
                return

            # Project / budget come ONLY from the frozen preview (ignore client).
            frozen_project = pending.payload.get("active_project")
            frozen_budget = pending.payload.get("token_budget")
            if frozen_budget is None:
                frozen_budget = 50000

            svc = get_overlord_service()
            actor_id = getattr(actor, "id", None)
            actor_role = getattr(actor, "role", None)

            # Run governance on the frozen task + frozen project (fail closed).
            yield thinking_event("Running governance checks...")
            gov = svc.run_governance_check(frozen_task, frozen_project)
            if not isinstance(gov, dict) or not gov.get("approved"):
                violations = (gov or {}).get("violations", []) if isinstance(gov, dict) else []
                msg = (
                    violations[0]["message"]
                    if violations
                    else "Blocked by governance"
                )
                yield error_event(f"Governance: {msg}")
                return

            # Bind apply to the frozen preview before side effects.
            preview = store.consume(
                request.preview_id,
                actor_id=actor_id,
                actor_role=actor_role,
                expected_action_type="overlord.dispatch",
                expected_hash=request.content_hash,
            )

            yield thinking_event("Dispatching through work queue...")

            # Execute ONLY the frozen payload — never live client message/context.
            from backend.schemas.dispatch import DispatchContext

            # trust_level is server-set; client request.context.trust_level is ignored.
            trust = SERVER_TRUST_LEVEL
            frozen_request = request.model_copy(
                update={
                    "user_message": frozen_task,
                    "context": DispatchContext(
                        active_project=frozen_project,
                        token_budget=int(frozen_budget),
                        trust_level=trust,
                    ),
                }
            )
            result = svc.dispatch_from_chat(frozen_request)

            status = result.get("status", "unknown")
            reason = result.get("reason", "")
            task_id = result.get("task_id", "")

            if status == "failed":
                yield error_event(reason or "Dispatch failed")
                return

            yield result_event(
                reason or f"Dispatch {status} (task {task_id[:8]})",
                source="overlord",
                status=status,
                task_id=task_id,
                intent=Intent.DISPATCH_COMMAND,
                preview_id=preview.preview_id,
                frozen_task=frozen_task,
            )

        except Exception as e:
            logger.warning("Dispatch failed: %s", e)
            yield error_event(f"Dispatch failed: {e}")


# ── Module-level singleton ───────────────────────────────────────────────────

_router_instance: ConversationRouter | None = None


def get_conversation_router() -> ConversationRouter:
    """Get or create the singleton ConversationRouter."""
    global _router_instance
    if _router_instance is None:
        _router_instance = ConversationRouter()
    return _router_instance


def reset_conversation_router() -> None:
    """Reset the singleton (for testing)."""
    global _router_instance
    _router_instance = None
