"""Persist chat-tool admin settings in the app database."""
from __future__ import annotations

import json
import logging
import os

from sqlalchemy.orm import Session as DBSession

from backend.models.instance_setting import InstanceSetting
from backend.models.persona import Persona
from backend.models.persona_tool_allowlist import PersonaToolAllowlist
from backend.services.chat_tools.constants import (
    ENV_CHAT_TOOLS_ENABLED,
    SETTING_CHAT_TOOLS_ENABLED,
    SETTING_INSTANCE_ALLOWLIST,
    TIER1_DEFAULT_TOOLS,
)
from backend.services.chat_tools.deny import is_hard_denied
from backend.services.chat_tools.registry import registered_names

logger = logging.getLogger(__name__)


def _env_flag_enabled() -> bool:
    raw = os.getenv(ENV_CHAT_TOOLS_ENABLED)
    if raw is None or not str(raw).strip():
        return False
    return str(raw).strip().lower() in ("true", "1", "yes", "on")


def _parse_name_list(raw: str | None) -> list[str]:
    parsed = _parse_name_list_strict(raw)
    return [] if parsed is None else parsed


def _parse_name_list_strict(raw: str | None) -> list[str] | None:
    """Parse a JSON name list. Return None when the value is unparseable."""
    if raw is None:
        return []
    if not isinstance(raw, str):
        return None
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, list):
        return None
    names: list[str] = []
    for item in data:
        if not isinstance(item, str) or not item.strip():
            return None
        names.append(item.strip())
    return names


class ChatToolsSettings:
    """Read and write instance chat-tool settings.

    After an admin writes ``chat_tools_enabled``, the DB value wins over
    ``GANTRY_CHAT_TOOLS_ENABLED`` so a restart cannot silently reopen tools.
    """

    def __init__(self, db: DBSession):
        self.db = db
        self.failed = False

    def is_enabled(self) -> bool:
        stored = self._get(SETTING_CHAT_TOOLS_ENABLED)
        if self.failed:
            return False
        if stored is None:
            return _env_flag_enabled()
        return stored.strip().lower() in ("true", "1", "yes", "on")

    def instance_allowlist(self) -> list[str]:
        stored = self._get(SETTING_INSTANCE_ALLOWLIST)
        if self.failed:
            return []
        if stored is None:
            return list(TIER1_DEFAULT_TOOLS)
        # An admin-saved empty list stays empty; it does not reopen defaults.
        return _sanitize_allowlist(_parse_name_list(stored))

    def persona_allowlist(self, persona_id: int | None) -> list[str]:
        """Return the persona list. Empty means instance defaults."""
        if persona_id is None:
            return []
        try:
            row = (
                self.db.query(PersonaToolAllowlist)
                .filter(PersonaToolAllowlist.persona_id == persona_id)
                .first()
            )
        except Exception:
            self._fail_read("persona_tool_allowlists table is unavailable")
            return []
        if row is None:
            return []
        parsed = _parse_name_list_strict(row.tool_names)
        if parsed is None:
            return []
        return parsed

    def persona_allowlist_corrupt(self, persona_id: int | None) -> bool:
        """True when a saved persona allowlist cannot be parsed."""
        if persona_id is None:
            return False
        try:
            row = (
                self.db.query(PersonaToolAllowlist)
                .filter(PersonaToolAllowlist.persona_id == persona_id)
                .first()
            )
        except Exception:
            self._fail_read("persona_tool_allowlists table is unavailable")
            return False
        if row is None or row.tool_names is None:
            return False
        if isinstance(row.tool_names, str) and not row.tool_names.strip():
            return False
        return _parse_name_list_strict(row.tool_names) is None

    def snapshot(self) -> dict:
        personas = []
        try:
            rows = self.db.query(Persona).order_by(Persona.id.asc()).all()
        except Exception:
            self._fail_read("personas table is unavailable")
            rows = []
        for persona in rows:
            personas.append(
                {
                    "persona_id": persona.id,
                    "name": persona.name,
                    "is_system": persona.user_id is None,
                    "allowlist": self.persona_allowlist(persona.id),
                }
            )
        return {
            "enabled": self.is_enabled(),
            "setting_name": SETTING_CHAT_TOOLS_ENABLED,
            "env_name": ENV_CHAT_TOOLS_ENABLED,
            "instance_allowlist": self.instance_allowlist(),
            "available_tools": sorted(registered_names()),
            "personas": personas,
        }

    def set_enabled(self, enabled: bool) -> None:
        self._put(SETTING_CHAT_TOOLS_ENABLED, "true" if enabled else "false")

    def set_instance_allowlist(self, names: list[str]) -> list[str]:
        cleaned = _sanitize_allowlist(names)
        self._put(SETTING_INSTANCE_ALLOWLIST, json.dumps(cleaned))
        return cleaned

    def set_persona_allowlist(self, persona_id: int, names: list[str]) -> list[str]:
        persona = self.db.query(Persona).filter(Persona.id == persona_id).first()
        if persona is None:
            raise KeyError("persona not found")
        cleaned = _sanitize_allowlist(names, allow_empty=True)
        row = (
            self.db.query(PersonaToolAllowlist)
            .filter(PersonaToolAllowlist.persona_id == persona_id)
            .first()
        )
        payload = json.dumps(cleaned)
        if row is None:
            self.db.add(
                PersonaToolAllowlist(persona_id=persona_id, tool_names=payload)
            )
        else:
            row.tool_names = payload
        self.db.commit()
        return cleaned

    def _get(self, key: str) -> str | None:
        try:
            row = (
                self.db.query(InstanceSetting)
                .filter(InstanceSetting.key == key)
                .first()
            )
        except Exception:
            self._fail_read("instance_settings table is unavailable")
            return None
        if row is None:
            return None
        return row.value

    def _fail_read(self, message: str) -> None:
        self.failed = True
        logger.warning(message)
        try:
            self.db.rollback()
        except Exception:
            pass

    def _put(self, key: str, value: str) -> None:
        row = (
            self.db.query(InstanceSetting)
            .filter(InstanceSetting.key == key)
            .first()
        )
        if row is None:
            self.db.add(InstanceSetting(key=key, value=value))
        else:
            row.value = value
        self.db.commit()


def _sanitize_allowlist(names: list[str], allow_empty: bool = True) -> list[str]:
    known = registered_names()
    cleaned: list[str] = []
    seen: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            continue
        item = name.strip()
        if not item or item in seen:
            continue
        if is_hard_denied(item) or item not in known:
            continue
        seen.add(item)
        cleaned.append(item)
    if not cleaned and not allow_empty:
        return list(TIER1_DEFAULT_TOOLS)
    return cleaned
