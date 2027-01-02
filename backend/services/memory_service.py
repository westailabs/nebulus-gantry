"""
Memory Service for semantic search using ChromaDB.

Provides:
- Storage of message embeddings
- Retrieval of similar past conversations for context
- Used to augment LLM prompts with relevant history

Graceful degradation: If ChromaDB is unavailable, operations return
empty results without crashing the application.
"""
import logging
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.models.user import User
from backend.services.chroma_pool import get_vector_client

logger = logging.getLogger(__name__)


def _open_session() -> Session:
    from backend.dependencies import SessionLocal

    return SessionLocal()


class MemoryService:
    """
    Service for managing semantic memory using ChromaDB.

    Each user has their own collection for message storage and retrieval.
    Uses a shared VectorClient from the connection pool.
    """

    def __init__(self, user_id: int):
        """
        Initialize with user-specific collection name.

        Args:
            user_id: The user ID for which to create/access the collection.
        """
        self.user_id = user_id
        self._collection_name = f"user_{user_id}_messages"
        self._vector_client = None
        self._available = False

        try:
            self._vector_client = get_vector_client()
            if self._vector_client is None:
                raise ConnectionError("VectorClient unavailable")
            self._available = True
            logger.info(f"ChromaDB connected for user {user_id}")
        except Exception as e:
            logger.warning(f"ChromaDB unavailable: {e}. Memory service will be disabled.")

    @property
    def available(self) -> bool:
        """Check if the memory service is available."""
        return self._available

    async def embed_message(
        self,
        message_id: int,
        content: str,
        metadata: Optional[dict] = None
    ) -> Optional[bool]:
        """
        Embed a message and store in ChromaDB.

        Args:
            message_id: Unique identifier for the message.
            content: The message content to embed.
            metadata: Optional metadata (conversation_id, role, timestamp, etc.)

        Returns:
            True if successful, None if unavailable or failed.
        """
        if not self.available or self._vector_client is None:
            return None

        try:
            self._vector_client.add_documents(
                self._collection_name,
                ids=[f"msg_{message_id}"],
                documents=[content],
                metadatas=[metadata or {}],
            )
            logger.debug(f"Embedded message {message_id} for user {self.user_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to embed message {message_id}: {e}")
            return None

    async def search_similar(self, query: str, limit: int = 5) -> list[dict]:
        """
        Search for similar past messages.

        Args:
            query: The query text to search for similar messages.
            limit: Maximum number of results to return (default: 5).

        Returns:
            List of dictionaries containing:
                - content: The message content
                - score: Similarity score (distance)
                - metadata: Associated metadata
        """
        if not self.available or self._vector_client is None:
            return []

        try:
            results = self._vector_client.search(
                self._collection_name, query, n_results=limit
            )

            # Vector IDs are only candidates; SQL owns both access and content.
            ids = results.get("ids") or [[]]
            candidate_ids = [
                int(value[4:]) for value in ids[0]
                if isinstance(value, str) and re.fullmatch(r"msg_[1-9][0-9]*", value)
            ]
            if not candidate_ids:
                return []
            document_batches = results.get("documents")
            if (
                not isinstance(document_batches, list)
                or not document_batches
                or not isinstance(document_batches[0], list)
            ):
                return []
            documents = document_batches[0]
            with _open_session() as db:
                messages = db.execute(
                    select(Message).join(Conversation).join(
                        User, Conversation.user_id == User.id,
                    ).where(
                        Message.id.in_(candidate_ids),
                        User.id == self.user_id,
                        Conversation.created_at >= User.created_at,
                        Message.created_at >= User.created_at,
                    )
                ).scalars().all()
                owned_messages = {
                    f"msg_{message.id}": {
                        "content": message.content,
                        "metadata": {
                            "conversation_id": message.conversation_id,
                            "role": message.role,
                            "timestamp": (
                                message.created_at.isoformat()
                                if message.created_at is not None else None
                            ),
                        },
                    }
                    for message in messages
                }

            formatted_results = []
            distances = results["distances"][0] if results.get("distances") else []
            seen = set()
            for i, result_id in enumerate(ids[0]):
                if not isinstance(result_id, str) or result_id in seen:
                    continue
                message = owned_messages.get(result_id)
                # A reused ID must not expose scores derived from old content.
                if (
                    message is not None
                    and i < len(documents)
                    and isinstance(documents[i], str)
                    and documents[i] == message["content"]
                ):
                    formatted_results.append({
                        **message,
                        "score": distances[i] if i < len(distances) else 0,
                    })
                    seen.add(result_id)
            return formatted_results
        except Exception as e:
            logger.error(f"Failed to search similar messages: {e}")
            return []
