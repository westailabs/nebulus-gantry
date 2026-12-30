"""Key/value rows for instance-wide admin settings persisted in the app DB."""
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, String, Text

from backend.database import Base


class InstanceSetting(Base):
    """One persisted instance setting.

    Chat-tools flags live here so a process restart cannot silently reopen a
    tool the admin turned off. ``value`` is a JSON string.
    """

    __tablename__ = "instance_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
