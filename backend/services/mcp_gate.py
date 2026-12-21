"""MCP tool classification and gated execution helpers."""
from __future__ import annotations

import re
from typing import Any

# Tools whose names match these patterns are treated as writes (default deny).
_WRITE_NAME_RE = re.compile(
    r"(write|create|update|delete|remove|put|post|patch|mutate|"
    r"insert|drop|exec|run|apply|set_|add_|send|upload|deploy)",
    re.IGNORECASE,
)

# Explicit read allow-list prefixes / names (auth still required).
_READ_NAME_RE = re.compile(
    r"^(list_|get_|search_|find_|read_|fetch_|describe_|show_|query_|"
    r"status_|health|ping)",
    re.IGNORECASE,
)


def is_write_tool(name: str, meta: dict[str, Any] | None = None) -> bool:
    """Classify an MCP tool as write (True) or read (False).

    Unknown tools default to write (deny without preview). Explicit
    ``mutating`` / ``read_only`` metadata wins when present.
    """
    meta = meta or {}
    if "mutating" in meta:
        return bool(meta["mutating"])
    if "read_only" in meta:
        return not bool(meta["read_only"])
    if _READ_NAME_RE.search(name) and not _WRITE_NAME_RE.search(name):
        return False
    if _WRITE_NAME_RE.search(name):
        return True
    # Default deny: treat as write.
    return True
