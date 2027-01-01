"""Persisted high-water marks for conversation and message IDs."""
from sqlalchemy import Column, Integer, String

from backend.database import Base


class ChatIdHighWater(Base):
    """Highest conversation or message ID observed after the integrity migration.

    The stored value only rises. It does not record IDs that were deleted
    before the migration unless those IDs still appear in live rows,
    quarantine tables, or audit history.
    """

    __tablename__ = "chat_id_high_water"

    name = Column(String(32), primary_key=True)
    max_id = Column(Integer, nullable=False, default=0)
