from sqlalchemy import Column, ForeignKey, Integer, Text, UniqueConstraint

from backend.database import Base


class DocumentChunk(Base):
    """SQL-backed source text for rebuilding a user's vector collection."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index"),
    )

    id = Column(Integer, primary_key=True)
    document_id = Column(
        Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
