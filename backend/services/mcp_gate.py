"""MCP tool classification — Gantry-owned read allowlist (server-side).

Tool-advertised ``read_only`` / ``mutating`` metadata is **ignored**. Unknown
tools default to write (require an approved preview).
"""
from __future__ import annotations

from typing import Any

# Exact tool names Gantry treats as reads. Everything else is a write.
# Keep this list narrow; prefer adding names deliberately over pattern matching
# that would classify ``query_cypher`` or ``list_and_purge`` as safe.
MCP_READ_ALLOWLIST: frozenset[str] = frozenset(
    {
        "list_tools",
        "list_files",
        "list_projects",
        "get_file",
        "get_status",
        "get_health",
        "search_docs",
        "search_files",
        "find_files",
        "read_file",
        "fetch_file",
        "describe_tool",
        "show_status",
        "status",
        "health",
        "ping",
    }
)


def is_write_tool(name: str, meta: dict[str, Any] | None = None) -> bool:
    """Classify an MCP tool as write (True) or read (False).

    ``meta`` is accepted for call-site compatibility but never trusted.
    """
    _ = meta  # intentionally unused — server-side allowlist only
    if name in MCP_READ_ALLOWLIST:
        return False
    return True
