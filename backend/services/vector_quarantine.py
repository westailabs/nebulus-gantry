"""Quarantine legacy per-user Chroma collections without deleting their data."""
from __future__ import annotations

import uuid
import re
import logging
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.models.pending_vector_cleanup import PendingVectorCleanup
from backend.models.user import User

logger = logging.getLogger(__name__)
_USER_COLLECTION = re.compile(r"^user_(\d+)_(.+)$")


def _collection_names(client) -> list[str]:
    names = []
    offset = 0
    while True:
        page = client.list_collections(limit=100, offset=offset)
        names.extend(item if isinstance(item, str) else item.name for item in page)
        if len(page) < 100:
            return names
        offset += len(page)


def quarantine_user_collection(
    client, user_id: int, kind: str, *, reason: str = "user-delete"
) -> str | None:
    """Rename an active user collection so application searches cannot reach it."""
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", kind):
        raise ValueError("Unsupported user collection")
    return _quarantine_named_collection(
        client, f"user_{int(user_id)}_{kind}", user_id, kind, reason
    )


def _quarantine_named_collection(client, name, user_id, kind, reason):
    names = set(_collection_names(client))
    if name not in names:
        return None
    collection = client.get_collection(name=name)

    archived_name = f"quarantine_{int(user_id)}_{kind[:100]}_{uuid.uuid4().hex[:12]}"
    metadata = dict(collection.metadata or {})
    metadata.update(
        {
            "gantry_quarantined_from": name,
            "gantry_quarantined_at": datetime.now(timezone.utc).isoformat(),
            "gantry_quarantined_by": reason,
        }
    )
    collection.modify(name=archived_name, metadata=metadata)
    return archived_name


def schedule_user_cleanup(db: Session, user_id: int) -> None:
    for kind in ("documents", "messages"):
        name = f"user_{user_id}_{kind}"
        if db.get(PendingVectorCleanup, name) is None:
            db.add(PendingVectorCleanup(collection_name=name, user_id=user_id))


def retry_vector_cleanups(engine, client, *, after_delete=None) -> None:
    """Retry queued renames under a lock preventing replacement user inserts."""
    with Session(engine) as db:
        if engine.dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        elif engine.dialect.name == "postgresql":
            db.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        if after_delete is not None:
            user_id, callback = after_delete
            if db.get(User, user_id) is None:
                callback()
        if client is None:
            logger.warning("ChromaDB cleanup unavailable; pending cleanups retained")
            db.commit()
            return
        pending = db.query(PendingVectorCleanup).all()
        completed = 0
        for item in pending:
            match = _USER_COLLECTION.fullmatch(item.collection_name)
            if not match or int(match.group(1)) != item.user_id:
                logger.error("Invalid pending collection cleanup for user_id=%s", item.user_id)
                continue
            if db.get(User, item.user_id) is not None:
                logger.warning("Skipping vector cleanup for live user_id=%s", item.user_id)
                continue
            try:
                _quarantine_named_collection(
                    client, item.collection_name, item.user_id, match.group(2), "user-delete"
                )
            except Exception:
                logger.warning(
                    "ChromaDB cleanup failed for user_id=%s collection=%s",
                    item.user_id, match.group(2),
                )
                continue
            db.delete(item)
            completed += 1
        db.commit()
        logger.info("Vector cleanups completed=%s pending=%s", completed, len(pending) - completed)


def quarantine_orphaned_collections(engine, client) -> None:
    """Queue and quarantine collections that have no corresponding SQL user."""
    if client is None:
        logger.warning("ChromaDB orphan scan unavailable")
        return
    names = _collection_names(client)
    with Session(engine) as db:
        if engine.dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        elif engine.dialect.name == "postgresql":
            db.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        queued = 0
        for name in names:
            match = _USER_COLLECTION.fullmatch(name)
            if not match:
                continue
            user_id = int(match.group(1))
            if db.get(User, user_id) is None and db.get(PendingVectorCleanup, name) is None:
                db.add(PendingVectorCleanup(collection_name=name, user_id=user_id))
                queued += 1
        db.commit()
    logger.info("Orphaned vector collections queued=%s", queued)
    retry_vector_cleanups(engine, client)
