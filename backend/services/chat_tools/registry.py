"""Server-side chat tool registry. Chat may call only names listed here."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from backend.services.chat_tools.arithmetic import (
    ArithmeticError,
    evaluate_arithmetic,
)
from backend.services.chat_tools.constants import (
    DEFAULT_OUTPUT_CAP_BYTES,
    TOOL_CALCULATOR,
    TOOL_CURRENT_TIME,
)
from backend.services.chat_tools.deny import is_hard_denied


@dataclass(frozen=True)
class ToolSpec:
    """One registered chat tool."""

    name: str
    description: str
    parameters: dict
    tier: int
    timeout_seconds: float
    output_cap_bytes: int
    handler: Callable[[dict], str]


def _handle_current_time(_args: dict) -> str:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    return now.isoformat().replace("+00:00", "Z")


def _handle_calculator(args: dict) -> str:
    expression = args.get("expression", "")
    try:
        value = evaluate_arithmetic(expression)
    except ArithmeticError as exc:
        raise ValueError(str(exc)) from exc
    if value.is_integer():
        return str(int(value))
    return repr(value)


_TIME_SCHEMA = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_CALC_SCHEMA = {
    "type": "object",
    "properties": {
        "expression": {
            "type": "string",
            "maxLength": 200,
        },
    },
    "required": ["expression"],
    "additionalProperties": False,
}


def _build_registry() -> dict[str, ToolSpec]:
    tools = (
        ToolSpec(
            name=TOOL_CURRENT_TIME,
            description="Return the current UTC date and time.",
            parameters=_TIME_SCHEMA,
            tier=1,
            timeout_seconds=1.0,
            output_cap_bytes=DEFAULT_OUTPUT_CAP_BYTES,
            handler=_handle_current_time,
        ),
        ToolSpec(
            name=TOOL_CALCULATOR,
            description=(
                "Evaluate a numeric arithmetic expression. "
                "Supports +, -, *, /, parentheses, and **."
            ),
            parameters=_CALC_SCHEMA,
            tier=1,
            timeout_seconds=1.0,
            output_cap_bytes=DEFAULT_OUTPUT_CAP_BYTES,
            handler=_handle_calculator,
        ),
    )
    registry: dict[str, ToolSpec] = {}
    for spec in tools:
        if is_hard_denied(spec.name):
            raise RuntimeError(f"refusing to register denied tool {spec.name}")
        registry[spec.name] = spec
    return registry


REGISTRY: dict[str, ToolSpec] = _build_registry()


def get_tool(name: str) -> ToolSpec | None:
    """Return the registered tool, or None when the name is unknown."""
    if not isinstance(name, str):
        return None
    return REGISTRY.get(name)


def openai_tool_schema(spec: ToolSpec) -> dict[str, Any]:
    """OpenAI-style tool descriptor for /v1/chat/completions."""
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


def registered_names() -> frozenset[str]:
    return frozenset(REGISTRY)
