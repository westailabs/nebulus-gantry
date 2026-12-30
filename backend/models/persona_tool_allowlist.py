"""Per-persona chat-tool allowlists, stored off the persona form tables."""
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text

from backend.database import Base


class PersonaToolAllowlist(Base):
    """Allowlist of chat tool names for one persona.

    A missing row or an empty JSON list means "use instance defaults", not
    "every tool". Names still pass through the instance allowlist and the
    hard deny list before a tool is offered or executed.
    """

    __tablename__ = "persona_tool_allowlists"

    persona_id = Column(
        Integer,
        ForeignKey("personas.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tool_names = Column(Text, nullable=False, default="[]")
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
