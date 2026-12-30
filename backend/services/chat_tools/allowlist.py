"""Effective chat tools: instance settings ∩ persona list ∩ deny list."""
from __future__ import annotations

from backend.services.chat_tools.deny import is_hard_denied
from backend.services.chat_tools.registry import get_tool, registered_names
from backend.services.chat_tools.settings_store import ChatToolsSettings


def effective_tool_names(
    store: ChatToolsSettings,
    persona_id: int | None,
) -> list[str]:
    """Return tool names that may be offered or executed this turn.

    Empty persona list means instance defaults. Unknown and denied names
    never appear. When the master flag is off, the list is empty.
    """
    if not store.is_enabled() or store.failed:
        return []
    instance = [
        name for name in store.instance_allowlist()
        if _is_offerable(name)
    ]
    if store.failed:
        return []
    if store.persona_allowlist_corrupt(persona_id):
        return []
    persona = store.persona_allowlist(persona_id)
    if store.failed:
        return []
    if persona:
        allowed = set(persona)
        instance = [name for name in instance if name in allowed]
    return instance


def is_call_allowed(
    store: ChatToolsSettings,
    persona_id: int | None,
    name: str,
) -> tuple[bool, str]:
    """Return (allowed, reason) for one attempted tool name."""
    enabled = store.is_enabled()
    if store.failed:
        return False, "settings_error"
    if not enabled:
        return False, "instance_off"
    if is_hard_denied(name):
        return False, "deny_list"
    if get_tool(name) is None:
        return False, "unknown"
    instance = store.instance_allowlist()
    if store.failed:
        return False, "settings_error"
    if name not in instance:
        return False, "instance_allowlist"
    if store.persona_allowlist_corrupt(persona_id):
        return False, "persona_allowlist"
    persona = store.persona_allowlist(persona_id)
    if store.failed:
        return False, "settings_error"
    if persona and name not in persona:
        return False, "persona_allowlist"
    if name not in registered_names():
        return False, "unknown"
    return True, "allow"


def _is_offerable(name: str) -> bool:
    return (not is_hard_denied(name)) and get_tool(name) is not None
