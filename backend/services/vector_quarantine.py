"""Quarantine legacy per-user Chroma collections without deleting their data."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone


def quarantine_user_collection(
    client, user_id: int, kind: str, *, reason: str = "user-delete"
) -> str | None:
    """Rename an active user collection so application searches cannot reach it."""
    if kind not in {"documents", "messages"}:
        raise ValueError("Unsupported user collection")
    name = f"user_{int(user_id)}_{kind}"
    names = {
        item if isinstance(item, str) else item.name
        for item in client.list_collections()
    }
    if name not in names:
        return None
    collection = client.get_collection(name=name)

    archived_name = f"quarantine_{int(user_id)}_{kind}_{uuid.uuid4().hex[:12]}"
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
