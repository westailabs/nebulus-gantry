import os
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.models import Document, DocumentChunk, User  # noqa: E402
from backend.scripts import reindex_documents  # noqa: E402
from backend.services.document_service import DocumentService  # noqa: E402
from backend.services.vector_quarantine import quarantine_user_collection  # noqa: E402


class FakeCollection:
    def __init__(self, client, name, metadata=None, documents=None):
        self.client = client
        self.name = name
        self.metadata = metadata or {}
        self.documents = documents or []

    def modify(self, *, name, metadata=None):
        del self.client.collections[self.name]
        self.name = name
        if metadata is not None:
            self.metadata = metadata
        self.client.collections[name] = self


class FakeChroma:
    def __init__(self):
        self.collections = {}

    def add_collection(self, name, metadata=None, documents=None):
        collection = FakeCollection(self, name, metadata, documents)
        self.collections[name] = collection
        return collection

    def list_collections(self, *, limit=None, offset=0):
        return list(self.collections.values())[offset:][:limit]

    def get_collection(self, *, name):
        return self.collections[name]


class FakeVectorClient:
    def __init__(self, client):
        self.client = client

    def add_documents(self, collection_name, *, ids, documents, metadatas):
        collection = self.client.collections.get(collection_name)
        if collection is None:
            collection = self.client.add_collection(collection_name)
        collection.documents.extend(zip(ids, documents, metadatas))


def test_quarantine_renames_collection_without_deleting_data():
    client = FakeChroma()
    original = client.add_collection(
        "user_7_messages", documents=[("msg_1", "private memory", {})]
    )

    archived = quarantine_user_collection(client, 7, "messages")

    assert archived is not None
    assert archived.startswith("quarantine_7_messages_")
    assert archived in client.collections
    assert client.collections[archived].documents == original.documents
    assert client.collections[archived].metadata["gantry_quarantined_from"] == (
        "user_7_messages"
    )
    assert "user_7_messages" not in client.collections


def test_reindex_quarantines_legacy_data_and_reports_reupload(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(
            email="reindex@example.com",
            password_hash="x",
            display_name="Reindex",
            role="user",
        )
        db.add(user)
        db.flush()
        document = Document(
            user_id=user.id,
            filename="owned.txt",
            content_type="text/plain",
            file_size=1,
            chunk_count=1,
            status="ready",
            created_at=datetime.now(timezone.utc),
        )
        db.add(document)
        db.flush()
        db.add(
            DocumentChunk(
                document_id=document.id,
                chunk_index=0,
                content="SQL-owned source text",
            )
        )
        db.add(
            Document(
                user_id=user.id,
                filename="legacy.txt",
                content_type="text/plain",
                file_size=1,
                status="ready",
                created_at=datetime.now(timezone.utc),
            )
        )
        db.flush()
        legacy_id = db.query(Document.id).filter_by(filename="legacy.txt").scalar()
        db.commit()

    client = FakeChroma()
    client.add_collection(
        "user_1_documents", documents=[("legacy", "untrusted legacy text", {})]
    )
    client.add_collection(
        "user_1_messages", documents=[("old-memory", "old memory", {})]
    )
    vector = FakeVectorClient(client)
    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    monkeypatch.setattr(reindex_documents, "DATA_DIR", "nonexistent-test-graphs")
    monkeypatch.setattr(reindex_documents, "get_chroma_client", lambda: client)
    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: vector)

    report = reindex_documents.reindex()
    assert report["documents_requiring_reupload"] == 1
    assert report["reupload_by_user"] == [
        {"user_id": 1, "documents": [{"document_id": legacy_id, "filename": "legacy.txt"}]}
    ]
    assert "SQL-owned source text" not in str(report)
    assert "user_1_documents" in client.collections
    with Session(engine) as db:
        assert db.get(Document, legacy_id).status == "ready"

    result = reindex_documents.reindex(apply=True)
    active = client.get_collection(name="user_1_documents")
    assert result["quarantined_collections"] == 2
    assert result["reindexed_collections"] == 1
    assert result["documents_requiring_reupload"] == 1
    assert active.metadata["gantry_reindexed"] is True
    assert active.documents[0][1] == "SQL-owned source text"
    assert any(
        collection.documents == [("legacy", "untrusted legacy text", {})]
        for name, collection in client.collections.items()
        if name.startswith("quarantine_1_documents_")
    )

    with Session(engine) as db:
        assert db.get(Document, legacy_id).status == "needs_reupload"
        service = DocumentService(db)
        assert service.get_document(legacy_id, 1).status == "needs_reupload"
        assert service.get_document(legacy_id, 2) is None
        assert service.list_documents(2) == []
    assert reindex_documents.reindex()["reupload_by_user"] == report["reupload_by_user"]
    with pytest.raises(ValueError, match="not supported"):
        reindex_documents.reindex(apply=True, rollback=True)
    assert "user_1_messages" not in client.collections
    assert client.get_collection(name="user_1_documents").documents[0][1] == (
        "SQL-owned source text"
    )
    engine.dispose()


def test_reindex_marks_reupload_before_partial_quarantine_failure(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(email="owner@example.com", password_hash="x", display_name="Owner")
        db.add(user)
        db.flush()
        doc = Document(
            user_id=user.id, filename="old.txt", content_type="txt",
            file_size=1, status="ready",
        )
        db.add(doc)
        db.commit()
        doc_id = doc.id
    client = FakeChroma()
    client.add_collection("user_1_documents", documents=[("old", "legacy", {})])
    client.add_collection("user_1_messages")
    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    monkeypatch.setattr(reindex_documents, "DATA_DIR", "nonexistent-test-graphs")
    monkeypatch.setattr(reindex_documents, "get_chroma_client", lambda: client)
    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: None)

    def fail_messages(client, user_id, kind, **kwargs):
        if kind == "messages":
            raise RuntimeError("quarantine failed")
        return quarantine_user_collection(client, user_id, kind, **kwargs)

    monkeypatch.setattr(reindex_documents, "quarantine_user_collection", fail_messages)
    with pytest.raises(RuntimeError, match="quarantine failed"):
        reindex_documents.reindex(apply=True)
    assert "user_1_documents" not in client.collections
    assert "user_1_messages" in client.collections
    assert any(name.startswith("quarantine_1_documents_") for name in client.collections)
    with Session(engine) as db:
        assert db.get(Document, doc_id).status == "needs_reupload"
        assert DocumentService(db).get_document(doc_id, 1).status == "needs_reupload"
    assert reindex_documents.reindex()["documents_requiring_reupload"] == 1
    monkeypatch.setattr(
        reindex_documents, "quarantine_user_collection", quarantine_user_collection
    )
    reindex_documents.reindex(apply=True)
    assert "user_1_messages" not in client.collections
    with Session(engine) as db:
        assert db.get(Document, doc_id).status == "needs_reupload"
    engine.dispose()


def test_quarantine_legacy_visits_every_collection_page():
    class PagedChroma(FakeChroma):
        def list_collections(self, *, limit=100, offset=0):
            return super().list_collections(limit=limit, offset=offset)

    client = PagedChroma()
    for i in range(100):
        client.add_collection(f"other_{i}")
    client.add_collection("user_1_documents")
    client.add_collection("user_1_messages")
    client.add_collection("user_2_documents", metadata={"gantry_reindexed": True})

    assert reindex_documents._quarantine_legacy(client) == 2
    assert "user_1_documents" not in client.collections
    assert "user_1_messages" not in client.collections
    assert "user_2_documents" in client.collections
    assert len([name for name in client.collections if name.startswith("quarantine_1_")]) == 2


def test_reindex_archives_existing_canonical_collection_on_later_page(monkeypatch):
    class PagedChroma(FakeChroma):
        def list_collections(self, *, limit=100, offset=0):
            return super().list_collections(limit=limit, offset=offset)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(email="owner@example.com", password_hash="x", display_name="Owner")
        db.add(user)
        db.flush()
        doc = Document(
            user_id=user.id, filename="owned.txt", content_type="txt",
            file_size=1, chunk_count=1, status="ready",
        )
        db.add(doc)
        db.flush()
        db.add(DocumentChunk(document_id=doc.id, chunk_index=0, content="SQL text"))
        db.commit()
    client = PagedChroma()
    for i in range(100):
        client.add_collection(f"other_{i}")
    client.add_collection(
        "user_1_documents", metadata={"gantry_reindexed": True},
        documents=[("old", "old indexed text", {})],
    )
    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    monkeypatch.setattr(reindex_documents, "DATA_DIR", "nonexistent-test-graphs")
    monkeypatch.setattr(reindex_documents, "get_chroma_client", lambda: client)
    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: FakeVectorClient(client))

    reindex_documents.reindex(apply=True)
    assert client.get_collection(name="user_1_documents").documents[0][1] == "SQL text"
    assert any(
        collection.documents == [("old", "old indexed text", {})]
        for name, collection in client.collections.items()
        if name.startswith("quarantine_1_documents_")
    )
    engine.dispose()


def test_reindex_failure_leaves_cached_documents_pending_and_retryable(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i in range(2):
            user = User(email=f"owner{i}@example.com", password_hash="x", display_name="Owner")
            db.add(user)
            db.flush()
            doc = Document(
                user_id=user.id, filename=f"file{i}.txt", content_type="txt",
                file_size=1, chunk_count=1, status="ready",
            )
            db.add(doc)
            db.flush()
            db.add(DocumentChunk(document_id=doc.id, chunk_index=0, content=f"text{i}"))
        db.commit()
    client = FakeChroma()
    client.add_collection("user_1_documents")
    client.add_collection("user_2_documents")
    vector = FakeVectorClient(client)

    class FailSecondUser(FakeVectorClient):
        def add_documents(self, collection_name, **kwargs):
            if collection_name.startswith("reindex_2_"):
                raise RuntimeError("indexing failed")
            super().add_documents(collection_name, **kwargs)

    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    monkeypatch.setattr(reindex_documents, "DATA_DIR", "nonexistent-test-graphs")
    monkeypatch.setattr(reindex_documents, "get_chroma_client", lambda: client)
    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: FailSecondUser(client))

    with pytest.raises(RuntimeError, match="indexing failed"):
        reindex_documents.reindex(apply=True)
    with Session(engine) as db:
        service = DocumentService(db)
        assert service.list_documents(1)[0].status == "ready"
        assert service.list_documents(2)[0].status == "reindex_pending"
    assert "user_2_documents" not in client.collections
    report = reindex_documents.reindex()
    assert report["reindexable_documents"] == 2
    assert report["documents_requiring_reupload"] == 0

    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: vector)
    reindex_documents.reindex(apply=True)
    with Session(engine) as db:
        assert [doc.status for doc in db.query(Document).order_by(Document.id)] == [
            "ready", "ready"
        ]
    assert client.get_collection(name="user_2_documents").documents[0][1] == "text1"
    engine.dispose()


def test_reindex_stops_before_migration_when_evidence_scan_fails(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    monkeypatch.setattr(reindex_documents, "get_chroma_client", FakeChroma)
    migrated = []

    def fail(**kwargs):
        raise RuntimeError("evidence unavailable")

    monkeypatch.setattr(reindex_documents, "collect_user_id_evidence", fail)
    monkeypatch.setattr(
        reindex_documents, "migrate_user_id_autoincrement",
        lambda *args, **kwargs: migrated.append(True),
    )
    with pytest.raises(RuntimeError, match="evidence unavailable"):
        reindex_documents.reindex(apply=True)
    assert not migrated
    engine.dispose()


def test_reindex_migrates_orphaned_chat_before_user_ids(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text(
            "INSERT INTO messages (id, conversation_id, role, content) "
            "VALUES (9, 999, 'user', 'orphan')"
        ))
    client = FakeChroma()
    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    monkeypatch.setattr(reindex_documents, "DATA_DIR", "nonexistent-test-graphs")
    monkeypatch.setattr(reindex_documents, "get_chroma_client", lambda: client)
    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: None)

    reindex_documents.reindex(apply=True)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id FROM orphaned_messages")).scalar() == 9
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    engine.dispose()


def test_reindex_reports_incomplete_cache_per_owner(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        users = [
            User(email=f"user{i}@example.com", password_hash="x", display_name="User")
            for i in range(2)
        ]
        db.add_all(users)
        db.flush()
        docs = [
            Document(
                user_id=user.id, filename=f"file{i}.txt", content_type="txt",
                file_size=1, chunk_count=2, status="ready",
                created_at=datetime.now(timezone.utc),
            )
            for i, user in enumerate(users)
        ]
        db.add_all(docs)
        db.flush()
        db.add(DocumentChunk(document_id=docs[0].id, chunk_index=0, content="secret"))
        db.commit()
        expected = [
            {"user_id": user.id, "documents": [
                {"document_id": doc.id, "filename": doc.filename}
            ]}
            for user, doc in zip(users, docs)
        ]
    monkeypatch.setattr(reindex_documents, "get_engine", lambda _url: engine)
    report = reindex_documents.reindex()
    assert report["reupload_by_user"] == expected
    assert report["reindexable_documents"] == 0
    assert "secret" not in str(report)
    engine.dispose()
