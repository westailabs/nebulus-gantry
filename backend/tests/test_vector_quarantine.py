import os
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.models import Document, DocumentChunk, User  # noqa: E402
from backend.scripts import reindex_documents  # noqa: E402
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

    def list_collections(self):
        return list(self.collections.values())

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


def test_reindex_quarantines_legacy_data_and_restores_it_on_rollback(
    tmp_path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path / 'reindex.db'}")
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
    monkeypatch.setattr(reindex_documents, "get_chroma_client", lambda: client)
    monkeypatch.setattr(reindex_documents, "get_vector_client", lambda: vector)

    report = reindex_documents.reindex()
    assert report["documents_requiring_reupload"] == 1
    assert "user_1_documents" in client.collections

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

    rolled_back = reindex_documents.reindex(apply=True, rollback=True)
    assert rolled_back["restored_collections"] == 2
    assert client.get_collection(name="user_1_documents").documents == [
        ("legacy", "untrusted legacy text", {})
    ]
    assert client.get_collection(name="user_1_messages").documents == [
        ("old-memory", "old memory", {})
    ]
    engine.dispose()
