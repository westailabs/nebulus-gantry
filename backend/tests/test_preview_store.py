"""Unit tests for the Phase 0 frozen preview store."""
import os
from datetime import timedelta

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.preview_store import (  # noqa: E402
    PreviewAlreadyApplied,
    PreviewExpired,
    PreviewHashMismatch,
    PreviewNotApproved,
    PreviewNotFound,
    PreviewOwnerMismatch,
    PreviewStore,
    content_hash,
    reset_preview_store,
    utcnow,
)


@pytest.fixture(autouse=True)
def _clean_store():
    reset_preview_store()
    yield
    reset_preview_store()


def _approve(store, preview, actor_id=1, actor_role="admin"):
    return store.approve(
        preview.preview_id,
        actor_id=actor_id,
        actor_role=actor_role,
    )


class TestPreviewStore:
    def test_create_and_consume_once(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.dispatch",
            {"task": "run tests"},
            created_by=1,
            created_by_role="admin",
        )
        assert preview.preview_id
        assert preview.state == "created"
        assert preview.content_hash == content_hash(preview.payload)
        _approve(store, preview)
        consumed = store.consume(
            preview.preview_id, actor_id=1, actor_role="admin"
        )
        assert consumed.applied_at is not None
        assert consumed.state == "consumed"
        with pytest.raises(PreviewAlreadyApplied):
            store.consume(preview.preview_id, actor_id=1, actor_role="admin")

    def test_consume_without_approve_rejected(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.dispatch",
            {"task": "x"},
            created_by=1,
            created_by_role="user",
        )
        with pytest.raises(PreviewNotApproved):
            store.consume(preview.preview_id, actor_id=1, actor_role="user")

    def test_expired_preview_rejected(self):
        store = PreviewStore()
        now = utcnow()
        preview = store.create(
            "overlord.dispatch",
            {"task": "x"},
            created_by=1,
            created_by_role="admin",
            ttl_seconds=1,
            now=now - timedelta(seconds=10),
        )
        with pytest.raises(PreviewExpired):
            store.approve(
                preview.preview_id, actor_id=1, actor_role="admin", now=now
            )

    def test_hash_mismatch_rejected(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.dispatch",
            {"task": "x"},
            created_by=1,
            created_by_role="admin",
        )
        _approve(store, preview)
        with pytest.raises(PreviewHashMismatch):
            store.consume(
                preview.preview_id,
                actor_id=1,
                actor_role="admin",
                expected_hash="deadbeef",
            )

    def test_not_found(self):
        store = PreviewStore()
        with pytest.raises(PreviewNotFound):
            store.get("missing")

    def test_content_hash_stable(self):
        a = {"task": "t", "steps": [{"id": "1"}], "z": 1, "a": 2}
        b = {"a": 2, "z": 1, "steps": [{"id": "1"}], "task": "t"}
        assert content_hash(a) == content_hash(b)

    def test_action_type_mismatch(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.dispatch",
            {"task": "x"},
            created_by=1,
            created_by_role="admin",
        )
        _approve(store, preview)
        with pytest.raises(PreviewHashMismatch):
            store.consume(
                preview.preview_id,
                actor_id=1,
                actor_role="admin",
                expected_action_type="mcp.execute_tool",
            )

    def test_owner_mismatch_rejects_other_user(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.dispatch",
            {"task": "admin task"},
            created_by=10,
            created_by_role="admin",
        )
        _approve(store, preview, actor_id=10, actor_role="admin")
        with pytest.raises(PreviewOwnerMismatch):
            store.consume(
                preview.preview_id, actor_id=99, actor_role="user"
            )

    def test_admin_may_consume_other_users_preview(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.dispatch",
            {"task": "user task"},
            created_by=99,
            created_by_role="user",
        )
        # Creator approves; admin may consume (designed-in approver role).
        store.approve(preview.preview_id, actor_id=99, actor_role="user")
        consumed = store.consume(
            preview.preview_id, actor_id=1, actor_role="admin"
        )
        assert consumed.state == "consumed"

    def test_approve_requires_owner_or_admin(self):
        store = PreviewStore()
        preview = store.create(
            "overlord.halt",
            {"command": "halt"},
            created_by=10,
            created_by_role="admin",
        )
        with pytest.raises(PreviewOwnerMismatch):
            store.approve(preview.preview_id, actor_id=99, actor_role="user")
