"""Per-user preference document stored as typed JSON."""
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text
from sqlalchemy.orm import backref, relationship

from backend.database import Base


class UserPreference(Base):
    """One preferences row per user.

    ``settings`` is a JSON object. Known keys are defined by
    ``UserPreferencesData`` so later preferences can be added without a new
    table or column.
    """

    __tablename__ = "user_preferences"

    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    settings = Column(Text, nullable=False, default="{}")
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    user = relationship(
        "User",
        backref=backref(
            "preference_row",
            cascade="all, delete-orphan",
            uselist=False,
        ),
    )
