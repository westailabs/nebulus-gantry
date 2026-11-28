from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text

from backend.database import Base


class ClientManifest(Base):
    """Client list for one collection (JSON; see backend/services/client_resolver.py).

    Written by scripts/cpa_demo_seed.py through PUT /api/documents/collections/{id}/clients.
    A new table, so create_all adds it to an existing database without a migration.
    """

    __tablename__ = "client_manifests"

    collection_id = Column(Integer, ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    manifest = Column(Text, nullable=False)
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
