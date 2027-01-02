"""Quarantine legacy vectors and rebuild active collections from SQL chunk data."""
from __future__ import annotations

import argparse
import json
import logging
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, inspect
from sqlalchemy.orm import Session

from backend.chat_schema import migrate_chat_integrity
from backend.config import DATA_DIR, settings
from backend.database import get_engine
from backend.models import Document, DocumentChunk, User
from backend.services.chroma_pool import get_chroma_client, get_vector_client
from backend.services.vector_quarantine import quarantine_user_collection
from backend.user_schema import collect_user_id_evidence, migrate_user_id_autoincrement

logger = logging.getLogger(__name__)
_COLLECTION = re.compile(r"^user_(\d+)_(documents|messages)$")
BATCH_SIZE = 256


def _name(item) -> str:
    return item if isinstance(item, str) else item.name


def _collection_names(client) -> list[str]:
    names = []
    offset = 0
    while True:
        page = client.list_collections(limit=100, offset=offset)
        names.extend(_name(item) for item in page)
        if len(page) < 100:
            return names
        offset += len(page)


def _add_vector_batch(client, vector, name, batch) -> None:
    ids = [f"doc_{document.id}_chunk_{chunk.chunk_index}" for chunk, document in batch]
    texts = [chunk.content for chunk, _document in batch]
    metadatas = [
        {
            "document_id": document.id,
            "chunk_index": chunk.chunk_index,
            "filename": document.filename,
            "collection_id": document.collection_id or -1,
            "user_id": document.user_id,
            "document_created_at": document.created_at.isoformat(),
        }
        for chunk, document in batch
    ]
    if vector is not None:
        vector.add_documents(
            name,
            ids=ids,
            documents=texts,
            metadatas=metadatas,
        )
    else:
        collection = client.get_or_create_collection(name=name)
        collection.add(ids=ids, documents=texts, metadatas=metadatas)


def _quarantine_legacy(client) -> int:
    quarantined = 0
    for name in _collection_names(client):
        match = _COLLECTION.fullmatch(name)
        if not match:
            continue
        collection = client.get_collection(name=name)
        if (collection.metadata or {}).get("gantry_reindexed"):
            continue
        quarantine_user_collection(
            client, int(match.group(1)), match.group(2), reason="migration"
        )
        quarantined += 1
    return quarantined


def _set_indexable_status(documents, document_ids, status) -> None:
    for doc in documents:
        if doc.id in document_ids:
            doc.status = status


def reindex(*, apply: bool = False, rollback: bool = False) -> dict:
    """Report or apply safe collection quarantine and SQL-backed reindexing."""
    if rollback:
        raise ValueError("Restoring unverified legacy vectors is not supported")
    engine = get_engine(settings.database_url)
    if apply:
        client = get_chroma_client()
        if client is None:
            raise RuntimeError("ChromaDB is unavailable")
        evidence = collect_user_id_evidence(chroma_client=client, graph_dir=DATA_DIR)
        migrate_chat_integrity(engine)
        migrate_user_id_autoincrement(engine, evidence_user_ids=evidence)
        DocumentChunk.__table__.create(bind=engine, checkfirst=True)
    with Session(engine) as db:
        users = {row.id for row in db.query(User.id).all()}
        documents = (
            db.query(Document)
            .filter(
                Document.status.in_(("ready", "reindex_pending", "needs_reupload")),
                Document.user_id.in_(users or {-1}),
            )
            .order_by(Document.user_id, Document.id)
            .all()
        )
        chunk_stats = {}
        if inspect(engine).has_table(DocumentChunk.__tablename__) and documents:
            chunk_stats = {
                row.document_id: (row.count, row.first, row.last)
                for row in db.query(
                    DocumentChunk.document_id,
                    func.count(DocumentChunk.id).label("count"),
                    func.min(DocumentChunk.chunk_index).label("first"),
                    func.max(DocumentChunk.chunk_index).label("last"),
                )
                .filter(DocumentChunk.document_id.in_([doc.id for doc in documents]))
                .group_by(DocumentChunk.document_id)
                .all()
            }
        docs_with_chunks = {
            doc.id for doc in documents
            if doc.status in ("ready", "reindex_pending")
            and doc.created_at is not None
            and doc.chunk_count
            and chunk_stats.get(doc.id) == (doc.chunk_count, 0, doc.chunk_count - 1)
        }
        reupload = [doc for doc in documents if doc.id not in docs_with_chunks]
        by_user = {}
        for doc in reupload:
            by_user.setdefault(doc.user_id, []).append(
                {"document_id": doc.id, "filename": doc.filename}
            )
        counts = {
            "users": len(users),
            "ready_documents": sum(doc.status == "ready" for doc in documents),
            "reindexable_documents": len(docs_with_chunks),
            "documents_requiring_reupload": len(reupload),
            "reupload_by_user": [
                {"user_id": user_id, "documents": docs}
                for user_id, docs in sorted(by_user.items())
            ],
            "quarantined_collections": 0,
            "reindexed_collections": 0,
        }
        if not apply:
            return counts

        for doc in reupload:
            doc.status = "needs_reupload"
        _set_indexable_status(documents, docs_with_chunks, "reindex_pending")
        db.commit()
        counts["quarantined_collections"] = _quarantine_legacy(client)
        vector = get_vector_client()
        for user_id in sorted({doc.user_id for doc in documents if doc.id in docs_with_chunks}):
            owned_documents = [doc for doc in documents if doc.user_id == user_id]
            rows = (
                db.query(DocumentChunk, Document)
                .join(Document, Document.id == DocumentChunk.document_id)
                .filter(
                    Document.user_id == user_id,
                    Document.status == "reindex_pending",
                    Document.created_at.is_not(None),
                    DocumentChunk.document_id.in_(
                        [doc.id for doc in owned_documents if doc.id in docs_with_chunks]
                    ),
                )
                .order_by(Document.id, DocumentChunk.chunk_index)
                .all()
            )
            stage_name = f"reindex_{user_id}_{uuid.uuid4().hex[:12]}"
            for offset in range(0, len(rows), BATCH_SIZE):
                batch = rows[offset:offset + BATCH_SIZE]
                _add_vector_batch(client, vector, stage_name, batch)

            canonical = f"user_{user_id}_documents"
            if canonical in _collection_names(client):
                old = client.get_collection(name=canonical)
                archived = f"quarantine_{user_id}_documents_{uuid.uuid4().hex[:12]}"
                metadata = dict(old.metadata or {})
                metadata.update(
                    {
                        "gantry_quarantined_from": canonical,
                        "gantry_quarantined_at": datetime.now(timezone.utc).isoformat(),
                        "gantry_quarantined_by": "reindex",
                        "gantry_reindexed_archive": True,
                    }
                )
                old.modify(name=archived, metadata=metadata)
            staged = client.get_collection(name=stage_name)
            metadata = dict(staged.metadata or {})
            metadata["gantry_reindexed"] = True
            staged.modify(name=canonical, metadata=metadata)
            _set_indexable_status(owned_documents, docs_with_chunks, "ready")
            db.commit()
            counts["reindexed_collections"] += 1
        return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="quarantine legacy collections and rebuild from SQL-owned chunks",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    if args.rollback:
        parser.error("restoring unverified legacy vectors is not supported")
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(reindex(apply=args.apply), indent=2))


if __name__ == "__main__":
    main()
