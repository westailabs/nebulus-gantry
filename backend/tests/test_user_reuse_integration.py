"""Cross-service regression for deleted user IDs with no retained SQL audit."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.models.user import User
from backend.services.document_service import DocumentService
from backend.services.graph_service import GraphService
from backend.services.memory_service import MemoryService
from backend.user_schema import collect_user_id_evidence, migrate_user_id_autoincrement


class RetainedVectors:
    """In-process Chroma evidence and vector storage, with no network access."""

    def __init__(self):
        self.collections = {}

    def list_collections(self, *, limit, offset):
        return list(self.collections)[offset:offset + limit]

    def get_collection(self, *, name):
        return SimpleNamespace(metadata={})

    def add_documents(self, name, *, ids, documents, metadatas):
        self.collections.setdefault(name, {}).update({
            result_id: (document, metadata)
            for result_id, document, metadata in zip(ids, documents, metadatas)
        })

    def search(self, name, query, *, n_results):
        rows = list(self.collections.get(name, {}).items())[:n_results]
        return {
            "ids": [[result_id for result_id, _ in rows]],
            "documents": [[row[0] for _, row in rows]],
            "metadatas": [[row[1] for _, row in rows]],
            "distances": [[0.01 for _ in rows]],
        }


def test_no_audit_deleted_user_evidence_prevents_cross_service_reuse(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'isolated.db'}")
    factory = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    vectors = RetainedVectors()
    graph_dir = tmp_path / "graphs"
    monkeypatch.setattr("backend.services.memory_service._open_session", factory)
    monkeypatch.setattr("backend.services.graph_service._open_session", factory)
    monkeypatch.setattr("backend.services.graph_service.DATA_DIR", str(graph_dir))
    monkeypatch.setattr("backend.services.memory_service.get_vector_client", lambda: vectors)
    monkeypatch.setattr("backend.services.document_service.get_vector_client", lambda: vectors)
    try:
        # Simulate the pre-migration schema, which forgets the highest deleted ID.
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE users"))
            legacy_ddl = str(CreateTable(User.__table__).compile(dialect=engine.dialect))
            conn.execute(text(legacy_ddl.replace(" AUTOINCREMENT", "")))
        with factory() as db:
            db.add_all([
                User(id=1, email="live@example.com", password_hash="test", display_name="Live"),
                User(id=90, email="old@example.com", password_hash="test", display_name="Old",
                     created_at=datetime(2024, 1, 1)),
            ])
            db.flush()
            db.add(Conversation(id=1, user_id=90, title="Private"))
            db.flush()
            db.add(Message(id=1, conversation_id=1, role="user", content="Old account secret"))
            db.commit()

        old_memory = MemoryService(90)
        assert asyncio.run(old_memory.embed_message(1, "Old account secret")) is True
        assert asyncio.run(old_memory.search_similar("secret"))[0]["content"] == "Old account secret"
        old_graph = GraphService(90)
        old_graph.add_fact("Old account", "owns", "Private secret")
        old_graph.save()
        old_graph_path = graph_dir / "user_90_graph.json"
        retained_graph = old_graph_path.read_bytes()

        with factory() as db:
            db.execute(delete(Conversation).where(Conversation.user_id == 90))
            db.execute(delete(User).where(User.id == 90))
            db.commit()
            assert db.execute(text("SELECT COUNT(*) FROM audit_events")).scalar_one() == 0
            assert db.execute(text("SELECT COUNT(*) FROM pending_vector_cleanups")).scalar_one() == 0
            assert db.execute(text("SELECT seq FROM sqlite_sequence WHERE name='users'")).first() is None
            assert db.execute(select(User.id)).scalars().all() == [1]

        evidence = collect_user_id_evidence(chroma_client=vectors, graph_dir=graph_dir)
        assert evidence == {90}
        migrate_user_id_autoincrement(engine, evidence_user_ids=evidence)
        with factory() as db:
            replacement = User(
                email="replacement@example.com", password_hash="test", display_name="Replacement",
            )
            db.add(replacement)
            db.commit()
            replacement_id = replacement.id
        assert replacement_id > 90
        assert old_graph_path.read_bytes() == retained_graph
        assert vectors.collections["user_90_messages"]["msg_1"][0] == "Old account secret"

        replacement_memory = MemoryService(replacement_id)
        assert asyncio.run(replacement_memory.search_similar("secret")) == []
        replacement_graph = GraphService(replacement_id)
        assert replacement_graph.get_related("Old account") == []
        assert replacement_graph.graph.number_of_nodes() == 0

        # Even misrouted retained artifacts cannot bypass current SQL ownership.
        vectors.collections[f"user_{replacement_id}_messages"] = dict(
            vectors.collections["user_90_messages"]
        )
        assert asyncio.run(replacement_memory.search_similar("secret")) == []
        (graph_dir / f"user_{replacement_id}_graph.json").write_bytes(retained_graph)
        assert GraphService(replacement_id).graph.number_of_nodes() == 0

        with factory() as db:
            upload = DocumentService(db).upload_document(
                replacement_id, "own.txt", b"Replacement account's own upload.", "txt",
            )
            assert upload.status == "ready"
            assert upload.user_id == replacement_id
            indexed = vectors.collections[f"user_{replacement_id}_documents"]
            assert len(indexed) == upload.chunk_count == 1
            content, metadata = next(iter(indexed.values()))
            assert content == "Replacement account's own upload."
            assert metadata["user_id"] == replacement_id
            assert metadata["document_id"] == upload.id
            assert metadata["document_created_at"] == upload.created_at.isoformat()
    finally:
        engine.dispose()
