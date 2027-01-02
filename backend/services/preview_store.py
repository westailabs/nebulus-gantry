"""Frozen action-preview store for Phase 0 write gates.

Lifecycle: ``created`` → ``approved`` → ``consumed``, or ``created`` → ``denied``.
Execute/consume requires ``approved``; a denied preview can never be approved.
Ownership is bound at create time; consume requires the same user, or an
admin approver role.

TTL: ``DEFAULT_PREVIEW_TTL_SECONDS`` (900) is the safe default; operators
override it with ``GANTRY_PREVIEW_TTL_SECONDS`` (see :func:`get_preview_ttl_seconds`).
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from backend.config import DEFAULT_PREVIEW_TTL_SECONDS, settings

PreviewState = Literal["created", "approved", "consumed", "denied"]
ActorRole = Literal["admin", "user"]

STATE_CREATED: PreviewState = "created"
STATE_APPROVED: PreviewState = "approved"
STATE_CONSUMED: PreviewState = "consumed"
STATE_DENIED: PreviewState = "denied"


def get_preview_ttl_seconds() -> int:
    """Configured preview lifetime in seconds (``GANTRY_PREVIEW_TTL_SECONDS``, default 900)."""
    ttl = int(getattr(settings, "preview_ttl_seconds", DEFAULT_PREVIEW_TTL_SECONDS))
    return ttl if ttl >= 1 else DEFAULT_PREVIEW_TTL_SECONDS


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
    """Preview was already consumed."""


class PreviewHashMismatch(PreviewError):
    pass


class PreviewNotApproved(PreviewError):
    """Execute/consume attempted while still in ``created`` state."""


class PreviewDenied(PreviewNotApproved):
    """Preview was denied; it can no longer be approved or consumed."""


class PreviewOwnerMismatch(PreviewError):
    """Caller is neither the creator nor an admin approver."""


def _normalize_role(role: str | None) -> ActorRole:
    if role == "admin":
        return "admin"
    return "user"


def _can_act(preview: "ActionPreview", actor_id: int | None, actor_role: str | None) -> bool:
    """Creator may act; admin may act on any preview."""
    role = _normalize_role(actor_role)
    if role == "admin":
        return True
    if preview.created_by is None:
        return False
    return actor_id is not None and actor_id == preview.created_by


@dataclass
class ActionPreview:
    preview_id: str
    action_type: str
    payload: dict[str, Any]
    content_hash: str
    created_at: datetime
    expires_at: datetime
    created_by: int | None = None
    created_by_role: ActorRole | None = None
    state: PreviewState = STATE_CREATED
    approved_by: int | None = None
    approved_at: datetime | None = None
    denied_by: int | None = None
    denied_at: datetime | None = None
    applied_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def applied(self) -> bool:
        return self.state == STATE_CONSUMED or self.applied_at is not None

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
            "created_by_role": self.created_by_role,
            "state": self.state,
            "approved_by": self.approved_by,
            "approved_at": self.approved_at.isoformat() if self.approved_at else None,
            "denied_by": self.denied_by,
            "denied_at": self.denied_at.isoformat() if self.denied_at else None,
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

    def invalidate_user(self, user_id: int) -> int:
        """Remove pending previews created by a deleted user."""
        with self._lock:
            pending = [
                preview_id
                for preview_id, preview in self._previews.items()
                if preview.created_by == user_id
                and preview.state in (STATE_CREATED, STATE_APPROVED)
            ]
            for preview_id in pending:
                del self._previews[preview_id]
        return len(pending)

    def create(
        self,
        action_type: str,
        payload: dict[str, Any],
        *,
        created_by: int | None = None,
        created_by_role: str | None = None,
        ttl_seconds: int | None = None,
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        if not isinstance(payload, dict):
            raise PreviewError("payload must be a dict")
        frozen = json.loads(canonical_json(payload))
        now = now or utcnow()
        if ttl_seconds is None:
            ttl_seconds = get_preview_ttl_seconds()
        preview = ActionPreview(
            preview_id=str(uuid.uuid4()),
            action_type=action_type,
            payload=frozen,
            content_hash=content_hash(frozen),
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            created_by=created_by,
            created_by_role=_normalize_role(created_by_role) if created_by is not None else None,
            state=STATE_CREATED,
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

    def validate_for_approve(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        expected_hash: str | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        """Raise if approve would fail; does not mutate state.

        Callers that must audit before state change use this, then
        :meth:`approve` after a successful ``record_required``.
        """
        now = now or utcnow()
        with self._lock:
            return self._check_approvable(
                preview_id,
                actor_id=actor_id,
                actor_role=actor_role,
                expected_hash=expected_hash,
                now=now,
            )

    def _check_approvable(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None,
        expected_hash: str | None,
        now: datetime,
    ) -> ActionPreview:
        preview = self._previews.get(preview_id)
        if preview is None:
            raise PreviewNotFound(f"Preview not found: {preview_id}")
        if preview.is_expired(now):
            raise PreviewExpired(f"Preview expired: {preview_id}")
        if preview.state == STATE_CONSUMED:
            raise PreviewAlreadyApplied(f"Preview already applied: {preview_id}")
        if preview.state == STATE_DENIED:
            raise PreviewDenied(f"Preview was denied: {preview_id}")
        if expected_hash is not None and expected_hash != preview.content_hash:
            raise PreviewHashMismatch(
                f"Preview content hash mismatch: {preview_id}"
            )
        if not _can_act(preview, actor_id, actor_role):
            raise PreviewOwnerMismatch(
                "Preview may only be approved by its creator or an admin"
            )
        if preview.state not in (STATE_CREATED, STATE_APPROVED):
            raise PreviewNotApproved(
                f"Preview cannot be approved (state={preview.state})"
            )
        return preview

    def approve(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        expected_hash: str | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        """Transition ``created`` → ``approved``. Idempotent if already approved by same actor."""
        now = now or utcnow()
        with self._lock:
            preview = self._check_approvable(
                preview_id,
                actor_id=actor_id,
                actor_role=actor_role,
                expected_hash=expected_hash,
                now=now,
            )
            if preview.state == STATE_APPROVED:
                return preview
            preview.state = STATE_APPROVED
            preview.approved_by = actor_id
            preview.approved_at = now
            return preview

    def deny(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        """Transition ``created`` → ``denied``. Idempotent when already denied.

        Only the creator or an admin may deny. Consumed, approved, and expired
        previews cannot be denied.
        """
        now = now or utcnow()
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None:
                raise PreviewNotFound(f"Preview not found: {preview_id}")
            if not _can_act(preview, actor_id, actor_role):
                raise PreviewOwnerMismatch(
                    "Preview may only be denied by its creator or an admin"
                )
            if preview.state == STATE_DENIED:
                return preview
            if preview.state == STATE_CONSUMED:
                raise PreviewAlreadyApplied(f"Preview already applied: {preview_id}")
            if preview.is_expired(now):
                raise PreviewExpired(f"Preview expired: {preview_id}")
            if preview.state != STATE_CREATED:
                raise PreviewError(f"Preview cannot be denied (state={preview.state})")
            preview.state = STATE_DENIED
            preview.denied_by = actor_id
            preview.denied_at = now
            return preview

    def validate_for_deny(
        self,
        preview_id: str,
        *,
        actor_id: int | None,
        actor_role: str | None = None,
        now: datetime | None = None,
    ) -> ActionPreview:
        """Raise if deny would fail; does not mutate state (audit-before-change)."""
        now = now or utcnow()
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None:
                raise PreviewNotFound(f"Preview not found: {preview_id}")
            if not _can_act(preview, actor_id, actor_role):
                raise PreviewOwnerMismatch(
                    "Preview may only be denied by its creator or an admin"
                )
            if preview.state == STATE_DENIED:
                return preview
            if preview.state == STATE_CONSUMED:
                raise PreviewAlreadyApplied(f"Preview already applied: {preview_id}")
            if preview.is_expired(now):
                raise PreviewExpired(f"Preview expired: {preview_id}")
            if preview.state != STATE_CREATED:
                raise PreviewError(f"Preview cannot be denied (state={preview.state})")
            return preview

    def revert_approval(
        self,
        preview_id: str,
        *,
        expected_state: PreviewState = STATE_APPROVED,
    ) -> ActionPreview:
        """Roll approval back to ``created`` (used when post-approve audit fails)."""
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None:
                raise PreviewNotFound(f"Preview not found: {preview_id}")
            if preview.state != expected_state:
                return preview
            preview.state = STATE_CREATED
            preview.approved_by = None
            preview.approved_at = None
            return preview

    def consume(
        self,
        preview_id: str,
        *,
        actor_id: int | None = None,
        actor_role: str | None = None,
        expected_action_type: str | None = None,
        expected_hash: str | None = None,
        now: datetime | None = None,
        require_approved: bool = True,
    ) -> ActionPreview:
        """Mark a preview consumed exactly once; refuse expired/mismatched/unowned."""
        now = now or utcnow()
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None:
                raise PreviewNotFound(f"Preview not found: {preview_id}")
            if preview.state == STATE_CONSUMED or preview.applied_at is not None:
                raise PreviewAlreadyApplied(
                    f"Preview already applied: {preview_id}"
                )
            if preview.state == STATE_DENIED:
                raise PreviewDenied(f"Preview was denied: {preview_id}")
            if preview.is_expired(now):
                raise PreviewExpired(f"Preview expired: {preview_id}")
            if require_approved and preview.state != STATE_APPROVED:
                raise PreviewNotApproved(
                    f"Preview is not approved (state={preview.state})"
                )
            if not _can_act(preview, actor_id, actor_role):
                raise PreviewOwnerMismatch(
                    "Preview may only be consumed by its creator or an admin"
                )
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
            preview.state = STATE_CONSUMED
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
