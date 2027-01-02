from sqlalchemy import Column, Integer, String

from backend.database import Base


class PendingVectorCleanup(Base):
    __tablename__ = "pending_vector_cleanups"

    collection_name = Column(String, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
