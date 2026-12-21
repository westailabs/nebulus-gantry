"""Frozen action-preview store for Phase 0 write gates.

Every mutating tool path must create a preview (payload + SHA-256 content
hash + preview id) before apply. Apply consumes the preview by id and
refuses expired, reused, or hash-mismatched payloads.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

DEFAULT_PREVIEW_TTL_SECONDS = 3600


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def canonical_json(payload: dict[str, Any]) -> str:
    """Stable JSON serialization for hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def content_hash(payload: dict[str, Any]) -> str:
    """SHA-256 hex digest of the canonical payload."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


class PreviewError(Exception):
    """Base error for preview create/apply failures."""


class PreviewNotFound(PreviewError):
    pass


class PreviewExpired(PreviewError):
    pass


class PreviewAlreadyApplied(PreviewError):
    pass


class PreviewHashMismatch(PreviewError):
    pass


@dataclass
class ActionPreview:
    preview_id: str
    action_type: str
    payload: dict[str, Any]
    content_hash: str
    created_at: datetime
    expires_at: datetime
    created_by: int | None = None
    applied_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def applied(self) -> bool:
        return self.applied_at is not None

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or utcnow()) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "preview_id": self.preview_id,
            "action_type": self.action_type,
            "payload": self.payload,
            "content_hash": self.content_hash,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "created_by": self.created_by,
            "applied_at": self.applied_at.isoformat() if self.applied_at else None,
            "metadata": self.metadata,
        }


class PreviewStore:
    """Process-local preview registry (thread-safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._previews: dict[str, ActionPreview] = {}

    def clear(self) -> None:
        with self._lock:
            self._previews.clear()

    def create(
        self,
        action_type: str,
        payload: dict[str, Any],
        *,
        created_by: int | None = None,
        ttl_seconds: int = DEFAULT_PREVIEW_TTL_SECONDS,
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        if not isinstance(payload, dict):
            raise PreviewError("payload must be a dict")
        frozen = json.loads(canonical_json(payload))
        now = now or utcnow()
        preview = ActionPreview(
            preview_id=str(uuid.uuid4()),
            action_type=action_type,
            payload=frozen,
            content_hash=content_hash(frozen),
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            created_by=created_by,
            metadata=dict(metadata or {}),
        )
        with self._lock:
            self._previews[preview.preview_id] = preview
        return preview

    def get(self, preview_id: str) -> ActionPreview:
        with self._lock:
            preview = self._previews.get(preview_id)
        if preview is None:
            raise PreviewNotFound(f"Preview not found: {preview_id}")
        return preview

    def consume(
        self,
        preview_id: str,
        *,
        expected_action_type: str | None = None,
        expected_hash: str | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        """Mark a preview applied exactly once; refuse expired/mismatched/reused."""
        now = now or utcnow()
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None:
                raise PreviewNotFound(f"Preview not found: {preview_id}")
            if preview.applied:
                raise PreviewAlreadyApplied(
                    f"Preview already applied: {preview_id}"
                )
            if preview.is_expired(now):
                raise PreviewExpired(f"Preview expired: {preview_id}")
            if expected_action_type and preview.action_type != expected_action_type:
                raise PreviewHashMismatch(
                    f"Preview action_type mismatch: expected "
                    f"{expected_action_type}, got {preview.action_type}"
                )
            current_hash = content_hash(preview.payload)
            if current_hash != preview.content_hash:
                raise PreviewHashMismatch(
                    f"Preview payload hash drifted: {preview_id}"
                )
            if expected_hash is not None and expected_hash != preview.content_hash:
                raise PreviewHashMismatch(
                    f"Preview content hash mismatch: {preview_id}"
                )
            preview.applied_at = now
            return preview


_store: PreviewStore | None = None
_store_lock = threading.Lock()


def get_preview_store() -> PreviewStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = PreviewStore()
        return _store


def reset_preview_store() -> None:
    """Test helper — clear the singleton store."""
    global _store
    with _store_lock:
        if _store is not None:
            _store.clear()
        else:
            _store = PreviewStore()
