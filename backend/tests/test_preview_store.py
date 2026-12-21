"""Unit tests for the Phase 0 frozen preview store."""
import os
from datetime import timedelta

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.preview_store import (  # noqa: E402
    PreviewAlreadyApplied,
    PreviewExpired,
    PreviewHashMismatch,
    PreviewNotFound,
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


class TestPreviewStore:
    def test_create_and_consume_once(self):
        store = PreviewStore()
        preview = store.create("overlord.dispatch", {"task": "run tests"})
        assert preview.preview_id
        assert preview.content_hash == content_hash(preview.payload)
        consumed = store.consume(preview.preview_id)
        assert consumed.applied_at is not None
        with pytest.raises(PreviewAlreadyApplied):
            store.consume(preview.preview_id)

    def test_expired_preview_rejected(self):
        store = PreviewStore()
        now = utcnow()
        preview = store.create(
            "overlord.dispatch",
            {"task": "x"},
            ttl_seconds=1,
            now=now - timedelta(seconds=10),
        )
        with pytest.raises(PreviewExpired):
            store.consume(preview.preview_id, now=now)

    def test_hash_mismatch_rejected(self):
        store = PreviewStore()
        preview = store.create("overlord.dispatch", {"task": "x"})
        with pytest.raises(PreviewHashMismatch):
            store.consume(preview.preview_id, expected_hash="deadbeef")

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
        preview = store.create("overlord.dispatch", {"task": "x"})
        with pytest.raises(PreviewHashMismatch):
            store.consume(
                preview.preview_id,
                expected_action_type="mcp.execute_tool",
            )
