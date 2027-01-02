"""Quarantine legacy vectors and rebuild active collections from SQL chunk data."""
from __future__ import annotations

import argparse
import logging
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import get_engine
from backend.models import Document, DocumentChunk, User
from backend.services.chroma_pool import get_chroma_client, get_vector_client
from backend.services.vector_quarantine import quarantine_user_collection
from backend.user_schema import migrate_user_id_autoincrement

logger = logging.getLogger(__name__)
_COLLECTION = re.compile(r"^user_(\d+)_(documents|messages)$")
BATCH_SIZE = 256


def _name(item) -> str:
    return item if isinstance(item, str) else item.name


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
    for name in [_name(item) for item in client.list_collections()]:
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


def _restore_legacy(client) -> int:
    listed = client.list_collections()
    candidates: dict[str, list] = {}
    for item in listed:
        collection = item if not isinstance(item, str) else client.get_collection(name=item)
        metadata = collection.metadata or {}
        if metadata.get("gantry_quarantined_by") == "migration":
            candidates.setdefault(metadata["gantry_quarantined_from"], []).append(collection)
    known_names = {_name(item) for item in listed}

    restored = 0
    for original_name, archived in candidates.items():
        archived.sort(
            key=lambda collection: (collection.metadata or {}).get(
                "gantry_quarantined_at", ""
            ),
            reverse=True,
        )
        if original_name in known_names:
            quarantine_user_collection(
                client,
                int(_COLLECTION.fullmatch(original_name).group(1)),
                _COLLECTION.fullmatch(original_name).group(2),
                reason="rollback",
            )
        collection = archived[0]
        metadata = dict(collection.metadata or {})
        metadata.pop("gantry_quarantined_from", None)
        metadata.pop("gantry_quarantined_at", None)
        metadata.pop("gantry_quarantined_by", None)
        collection.modify(name=original_name, metadata=metadata or None)
        restored += 1
    return restored


def reindex(*, apply: bool = False, rollback: bool = False) -> dict[str, int]:
    """Report or apply safe collection quarantine and SQL-backed reindexing."""
    engine = get_engine(settings.database_url)
    if apply:
        migrate_user_id_autoincrement(engine)
        DocumentChunk.__table__.create(bind=engine, checkfirst=True)
    with Session(engine) as db:
        users = {row.id for row in db.query(User.id).all()}
        documents = (
            db.query(Document)
            .filter(Document.status == "ready", Document.user_id.in_(users or {-1}))
            .order_by(Document.user_id, Document.id)
            .all()
        )
        docs_with_chunks = set()
        if inspect(engine).has_table(DocumentChunk.__tablename__) and documents:
            docs_with_chunks = {
                row[0]
                for row in db.query(DocumentChunk.document_id)
                .join(Document, Document.id == DocumentChunk.document_id)
                .filter(
                    DocumentChunk.document_id.in_([doc.id for doc in documents]),
                    Document.created_at.is_not(None),
                )
                .distinct()
                .all()
            }
        counts = {
            "users": len(users),
            "ready_documents": len(documents),
            "reindexable_documents": len(docs_with_chunks),
            "documents_requiring_reupload": len(documents) - len(docs_with_chunks),
            "quarantined_collections": 0,
            "reindexed_collections": 0,
            "restored_collections": 0,
        }
        if not apply:
            return counts

        client = get_chroma_client()
        vector = get_vector_client()
        if client is None:
            raise RuntimeError("ChromaDB is unavailable")
        if rollback:
            counts["restored_collections"] = _restore_legacy(client)
            return counts

        counts["quarantined_collections"] = _quarantine_legacy(client)
        for user_id in sorted({doc.user_id for doc in documents if doc.id in docs_with_chunks}):
            owned_documents = [doc for doc in documents if doc.user_id == user_id]
            rows = (
                db.query(DocumentChunk, Document)
                .join(Document, Document.id == DocumentChunk.document_id)
                .filter(
                    Document.user_id == user_id,
                    Document.status == "ready",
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
            if canonical in {_name(item) for item in client.list_collections()}:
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
        help="restore the latest migration-quarantined legacy collections",
    )
    args = parser.parse_args()
    if args.rollback and not args.apply:
        parser.error("--rollback requires --apply")
    logging.basicConfig(level=logging.INFO)
    print(reindex(apply=args.apply, rollback=args.rollback))


if __name__ == "__main__":
    main()
