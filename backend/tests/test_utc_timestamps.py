"""API datetimes must be timezone-aware UTC so browsers can render local time."""
import os
from datetime import datetime, timezone

# Set test database URL before any backend imports.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.models.session import Session  # noqa: E402, F401
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.persona import Persona  # noqa: E402, F401
from backend.models.collection import Collection  # noqa: E402, F401
from backend.models.document import Document  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.chat_service import ChatService  # noqa: E402


@pytest.fixture(autouse=True)
def setup_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestSessionLocal
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db(setup_db):
    session = setup_db()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def test_user(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="user@test.com",
        password="correctpass",
        display_name="Test User",
        role="user",
    )
    token = auth.create_session(user.id)
    return user, token


@pytest.fixture
def admin_user(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="admin@test.com",
        password="adminpass123",
        display_name="Admin User",
        role="admin",
    )
    token = auth.create_session(user.id)
    return user, token


def assert_utc_aware(value: str) -> datetime:
    """Naive ISO strings parse as local time in browsers; require an offset or Z."""
    assert isinstance(value, str) and value, value
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, f"timestamp is timezone-naive: {value!r}"
    assert parsed.utcoffset() == timezone.utc.utcoffset(parsed)
    return parsed


class TestChatTimestampsAreUtcAware:
    def test_conversation_and_message_created_at_include_utc_offset(
        self, client, test_user, db
    ):
        _, token = test_user
        conv_id = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        ).json()["id"]
        user, _token = test_user
        stored = db.query(Conversation).filter(Conversation.id == conv_id).one()
        ChatService(db).add_message(
            stored.id,
            "user",
            "Hello from Central",
            user_id=user.id,
            created_at=stored.created_at,
        )

        listed = client.get(
            "/api/chat/conversations",
            cookies={"session_token": token},
        ).json()
        assert_utc_aware(listed[0]["created_at"])
        assert_utc_aware(listed[0]["updated_at"])

        detail = client.get(
            f"/api/chat/conversations/{conv_id}",
            cookies={"session_token": token},
        ).json()
        assert_utc_aware(detail["conversation"]["created_at"])
        assert_utc_aware(detail["conversation"]["updated_at"])
        assert_utc_aware(detail["messages"][0]["created_at"])

    def test_search_result_created_at_includes_utc_offset(
        self, client, test_user, db
    ):
        _, token = test_user
        conv_id = client.post(
            "/api/chat/conversations",
            cookies={"session_token": token},
        ).json()["id"]
        user, _token = test_user
        stored = db.query(Conversation).filter(Conversation.id == conv_id).one()
        ChatService(db).add_message(
            stored.id,
            "user",
            "unique-search-token-xyz",
            user_id=user.id,
            created_at=stored.created_at,
        )

        results = client.get(
            "/api/chat/search?q=unique-search-token-xyz",
            cookies={"session_token": token},
        ).json()["results"]
        assert results
        assert_utc_aware(results[0]["created_at"])


class TestOtherUiTimestampsAreUtcAware:
    def test_persona_created_at_includes_utc_offset(self, client, admin_user):
        _, token = admin_user
        created = client.post(
            "/api/admin/personas",
            json={"name": "Writer", "system_prompt": "Write clearly."},
            cookies={"session_token": token},
        )
        assert created.status_code == 201
        assert_utc_aware(created.json()["created_at"])

        listed = client.get(
            "/api/personas",
            cookies={"session_token": token},
        ).json()
        assert listed
        assert_utc_aware(listed[0]["created_at"])
