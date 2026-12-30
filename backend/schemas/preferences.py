"""Typed user preference payloads.

Add new optional fields here when more per-user settings are introduced.
Unknown keys in storage are ignored on read and preserved on write.
"""
from typing import Literal

from pydantic import BaseModel, Field

# Persona IDs are SQLite INTEGER values (signed 64-bit).
_MAX_PERSONA_ID = 2**63 - 1

ThemeId = Literal[
    "gantry-dark",
    "light",
    "cyberpunk",
    "dracula",
    "nord",
    "monokai",
    "solarized-dark",
    "railscasts",
    "grok-bot",
]


class UserPreferencesData(BaseModel):
    """Known preference keys stored in ``user_preferences.settings``."""

    default_persona_id: int | None = Field(
        default=None,
        description="Persona to assign when this user starts a new chat.",
    )
    theme: ThemeId | None = Field(
        default=None,
        description="UI color theme for this user.",
    )


class UserPreferencesUpdate(BaseModel):
    """Partial update. Omitted fields are left unchanged."""

    default_persona_id: int | None = Field(
        default=None,
        ge=1,
        le=_MAX_PERSONA_ID,
    )
    theme: ThemeId | None = None
