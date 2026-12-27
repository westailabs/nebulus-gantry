"""Typed user preference payloads.

Add new optional fields here when more per-user settings are introduced.
Unknown keys in storage are ignored on read and preserved on write.
"""
from pydantic import BaseModel, Field


class UserPreferencesData(BaseModel):
    """Known preference keys stored in ``user_preferences.settings``."""

    default_persona_id: int | None = Field(
        default=None,
        description="Persona to assign when this user starts a new chat.",
    )


class UserPreferencesUpdate(BaseModel):
    """Partial update. Omitted fields are left unchanged."""

    default_persona_id: int | None = None
