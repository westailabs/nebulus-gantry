"""
Tests for the Memory Service (VectorClient integration).

Tests cover:
- Embedding messages and storing via VectorClient
- Searching for similar messages
- Graceful degradation when ChromaDB is unavailable
"""
import asyncio
from datetime import datetime
import pytest
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.models.user import User


@pytest.fixture(autouse=True)
def memory_db(monkeypatch):
    """Recall is verified only against isolated SQL, never a live database."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr("backend.services.memory_service._open_session", factory)
    with factory() as db:
        db.add(User(
            id=42, email="owner@example.com", display_name="Owner",
            password_hash="test", created_at=datetime(2024, 1, 1),
        ))
        db.flush()
        db.add(Conversation(id=1, user_id=42, title="Owned"))
        db.flush()
        db.add_all([
            Message(id=1, conversation_id=1, content="Hello there", role="user",
                    created_at=datetime(2024, 1, 1)),
            Message(id=2, conversation_id=1, content="How are you", role="assistant",
                    created_at=datetime(2024, 1, 1, 0, 1)),
        ])
        db.commit()
    yield factory
    engine.dispose()


def _run(coro):
    """Run an async coroutine synchronously for testing."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def mock_vector_client():
    """Create a mock VectorClient with add_documents and search methods."""
    vc = MagicMock()
    vc.add_documents = MagicMock()
    vc.search = MagicMock(return_value={
        "ids": [["msg_1", "msg_2"]],
        "documents": [["Hello there", "How are you"]],
        "distances": [[0.1, 0.3]],
        "metadatas": [[
            {"conversation_id": 1, "role": "user", "timestamp": "2024-01-01T00:00:00"},
            {"conversation_id": 1, "role": "assistant", "timestamp": "2024-01-01T00:01:00"}
        ]]
    })
    return vc


class TestMemoryServiceInit:
    """Tests for MemoryService initialization."""

    def test_init_stores_collection_name(self, mock_vector_client):
        """Test that initialization stores user-specific collection name."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)

            assert service._collection_name == "user_42_messages"
            assert service.available is True

    def test_init_handles_connection_failure(self):
        """Test graceful handling when VectorClient is unavailable at init."""
        with patch("backend.services.memory_service.get_vector_client", return_value=None):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)

            assert service._vector_client is None
            assert service.available is False


class TestEmbedMessage:
    """Tests for the embed_message method."""

    def test_embed_message_stores_correctly(self, mock_vector_client):
        """Test that embed_message stores content via VectorClient."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            _run(service.embed_message(
                message_id=123,
                content="Hello, how can I help you?",
                metadata={"conversation_id": 1, "role": "user"}
            ))

            mock_vector_client.add_documents.assert_called_once_with(
                "user_42_messages",
                ids=["msg_123"],
                documents=["Hello, how can I help you?"],
                metadatas=[{"conversation_id": 1, "role": "user"}],
            )

    def test_embed_message_with_no_metadata(self, mock_vector_client):
        """Test embed_message works without metadata."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            _run(service.embed_message(message_id=456, content="Test message"))

            mock_vector_client.add_documents.assert_called_once_with(
                "user_42_messages",
                ids=["msg_456"],
                documents=["Test message"],
                metadatas=[{}],
            )

    def test_embed_message_when_unavailable(self):
        """Test embed_message returns gracefully when VectorClient unavailable."""
        with patch("backend.services.memory_service.get_vector_client", return_value=None):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            result = _run(service.embed_message(message_id=123, content="Test"))

            assert result is None

    def test_embed_message_handles_runtime_error(self, mock_vector_client):
        """Test embed_message handles errors during storage."""
        mock_vector_client.add_documents.side_effect = Exception("Storage error")

        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            result = _run(service.embed_message(message_id=123, content="Test"))

            assert result is None


class TestSearchSimilar:
    """Tests for the search_similar method."""

    def test_search_similar_returns_results(self, mock_vector_client):
        """Test that search_similar returns properly formatted results."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            results = _run(service.search_similar("Hello", limit=5))

            mock_vector_client.search.assert_called_once_with(
                "user_42_messages", "Hello", n_results=5
            )

            assert len(results) == 2
            assert results[0]["content"] == "Hello there"
            assert results[0]["score"] == 0.1
            assert results[0]["metadata"]["conversation_id"] == 1
            assert results[1]["content"] == "How are you"
            assert results[1]["score"] == 0.3

    def test_search_similar_respects_limit(self, mock_vector_client):
        """Test that search_similar passes limit to VectorClient."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            _run(service.search_similar("test query", limit=10))

            mock_vector_client.search.assert_called_once_with(
                "user_42_messages", "test query", n_results=10
            )

    def test_search_similar_default_limit(self, mock_vector_client):
        """Test that search_similar uses default limit of 5."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            _run(service.search_similar("test query"))

            mock_vector_client.search.assert_called_once_with(
                "user_42_messages", "test query", n_results=5
            )

    def test_search_similar_when_unavailable(self):
        """Test search_similar returns empty list when VectorClient unavailable."""
        with patch("backend.services.memory_service.get_vector_client", return_value=None):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            results = _run(service.search_similar("test query"))

            assert results == []

    def test_search_similar_handles_runtime_error(self, mock_vector_client):
        """Test search_similar handles errors during query."""
        mock_vector_client.search.side_effect = Exception("Query error")

        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            results = _run(service.search_similar("test query"))

            assert results == []

    def test_search_similar_handles_empty_results(self, mock_vector_client):
        """Test search_similar handles empty query results."""
        mock_vector_client.search.return_value = {
            "ids": [[]],
            "documents": [[]],
            "distances": [[]],
            "metadatas": [[]]
        }

        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            results = _run(service.search_similar("nonexistent query"))

            assert results == []

    def test_recall_rejects_foreign_deleted_and_ambiguous_ids(self, mock_vector_client, memory_db):
        from backend.services.memory_service import MemoryService

        with memory_db() as db:
            db.add(User(id=7, email="other@example.com", display_name="Other", password_hash="test"))
            db.flush()
            db.add(Conversation(id=7, user_id=7, title="Private"))
            db.flush()
            db.add(Message(id=7, conversation_id=7, role="user", content="Other account secret"))
            db.commit()
        mock_vector_client.search.return_value = {
            "ids": [["msg_7", "msg_999", "1", "msg_01", None, "msg_1", "msg_1"]],
            "documents": [["Private"] * 5 + ["Hello there", "Hello there"]],
            "metadatas": [[{"conversation_id": 1, "role": "user"}] * 7],
            "distances": [[0.1] * 7],
        }
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            results = _run(MemoryService(42).search_similar("Private"))
        assert [result["content"] for result in results] == ["Hello there"]

    def test_recall_rejects_stale_content_and_scores_after_id_reuse(self, mock_vector_client):
        from backend.services.memory_service import MemoryService

        mock_vector_client.search.return_value = {
            "ids": [["msg_1"]],
            "documents": [["Deleted owner's secret"]],
            "metadatas": [[{"conversation_id": 99, "role": "assistant", "private": "secret"}]],
            "distances": [[0.001]],
        }
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            results = _run(MemoryService(42).search_similar("secret"))
        assert results == []

    def test_recall_uses_sql_metadata_when_vector_content_matches(self, mock_vector_client):
        from backend.services.memory_service import MemoryService

        mock_vector_client.search.return_value = {
            "ids": [["msg_1"]],
            "documents": [["Hello there"]],
            "metadatas": [[{"conversation_id": 99, "private": "secret"}]],
            "distances": [[0.2]],
        }
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            results = _run(MemoryService(42).search_similar("Hello"))
        assert results == [{
            "content": "Hello there", "score": 0.2,
            "metadata": {"conversation_id": 1, "role": "user", "timestamp": "2024-01-01T00:00:00"},
        }]

    @pytest.mark.parametrize("documents", [None, [], [[]], [[None]], [["Hello there "]], ["Hello there"]])
    def test_recall_requires_available_exact_vector_content(self, mock_vector_client, documents):
        from backend.services.memory_service import MemoryService

        mock_vector_client.search.return_value = {
            "ids": [["msg_1"]], "documents": documents, "distances": [[0.001]],
        }
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            assert _run(MemoryService(42).search_similar("Hello")) == []

    def test_recall_filters_stale_candidate_without_misaligning_scores(self, mock_vector_client):
        from backend.services.memory_service import MemoryService

        mock_vector_client.search.return_value = {
            "ids": [["msg_1", "msg_2"]],
            "documents": [["Previous owner's secret", "How are you"]],
            "distances": [[0.001, 0.7]],
        }
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            results = _run(MemoryService(42).search_similar("secret"))
        assert len(results) == 1
        assert results[0]["content"] == "How are you"
        assert results[0]["score"] == 0.7

    def test_recall_without_ids_does_not_trust_legacy_metadata(self, mock_vector_client):
        from backend.services.memory_service import MemoryService

        mock_vector_client.search.return_value.pop("ids")
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            assert _run(MemoryService(42).search_similar("Hello")) == []

    def test_recall_fails_closed_on_sql_error(self, mock_vector_client, monkeypatch):
        from backend.services.memory_service import MemoryService

        monkeypatch.setattr(
            "backend.services.memory_service._open_session",
            MagicMock(side_effect=RuntimeError("SQL unavailable")),
        )
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            assert _run(MemoryService(42).search_similar("Hello")) == []

    @pytest.mark.parametrize("ambiguous_row", ["message", "conversation", "account"])
    def test_recall_rejects_rows_predating_account_or_unknown_account_age(
        self, mock_vector_client, memory_db, ambiguous_row
    ):
        from backend.services.memory_service import MemoryService

        with memory_db() as db:
            if ambiguous_row == "message":
                db.get(User, 42).created_at = datetime(2025, 1, 1)
            elif ambiguous_row == "conversation":
                db.get(Conversation, 1).created_at = datetime(2023, 1, 1)
            else:
                db.get(User, 42).created_at = None
            db.commit()
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            assert _run(MemoryService(42).search_similar("Hello")) == []


class TestMemoryServiceAvailability:
    """Tests for the availability property."""

    def test_available_when_connected(self, mock_vector_client):
        """Test that available is True when VectorClient is connected."""
        with patch("backend.services.memory_service.get_vector_client", return_value=mock_vector_client):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            assert service.available is True

    def test_not_available_when_disconnected(self):
        """Test that available is False when VectorClient is unavailable."""
        with patch("backend.services.memory_service.get_vector_client", return_value=None):
            from backend.services.memory_service import MemoryService

            service = MemoryService(user_id=42)
            assert service.available is False
