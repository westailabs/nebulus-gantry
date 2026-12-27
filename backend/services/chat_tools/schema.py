"""Minimal JSON-schema checks for chat tool arguments."""
from __future__ import annotations

import json
from typing import Any

from backend.services.chat_tools.constants import MAX_ARGUMENT_BYTES


class SchemaError(ValueError):
    """Raised when tool arguments fail size, JSON, or schema checks."""


def parse_arguments(raw: Any) -> dict:
    """Return a dict of arguments from a JSON object or JSON string."""
    if raw is None or raw == "":
        raw = {}
    if isinstance(raw, str):
        encoded = raw.encode("utf-8")
        if len(encoded) > MAX_ARGUMENT_BYTES:
            raise SchemaError("arguments exceed the size cap")
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaError("arguments are not valid JSON") from exc
    if not isinstance(raw, dict):
        raise SchemaError("arguments must be a JSON object")
    encoded = json.dumps(raw, separators=(",", ":"), default=str).encode("utf-8")
    if len(encoded) > MAX_ARGUMENT_BYTES:
        raise SchemaError("arguments exceed the size cap")
    return raw


def validate_against_schema(args: dict, schema: dict) -> dict:
    """Validate ``args`` against a small object schema subset."""
    if schema.get("type") != "object":
        raise SchemaError("tool schema must be an object")
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    additional = schema.get("additionalProperties", False)
    for key in required:
        if key not in args:
            raise SchemaError(f"missing required argument: {key}")
    if additional is False:
        extra = [key for key in args if key not in properties]
        if extra:
            raise SchemaError("unexpected argument: " + extra[0])
    for key, value in args.items():
        prop = properties.get(key)
        if prop is None:
            continue
        _check_type(key, value, prop)
    return args


def _check_type(key: str, value: Any, prop: dict) -> None:
    expected = prop.get("type")
    if expected == "string" and not isinstance(value, str):
        raise SchemaError(f"argument {key} must be a string")
    if expected == "number" and (
        isinstance(value, bool) or not isinstance(value, (int, float))
    ):
        raise SchemaError(f"argument {key} must be a number")
    if expected == "integer" and (
        isinstance(value, bool) or not isinstance(value, int)
    ):
        raise SchemaError(f"argument {key} must be an integer")
    if expected == "boolean" and not isinstance(value, bool):
        raise SchemaError(f"argument {key} must be a boolean")
    max_len = prop.get("maxLength")
    if expected == "string" and isinstance(max_len, int) and len(value) > max_len:
        raise SchemaError(f"argument {key} is too long")
