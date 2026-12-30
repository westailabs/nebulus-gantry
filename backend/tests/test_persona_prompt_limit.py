"""System persona prompts have a server-side maximum length."""
import os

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
from backend.models.persona import Persona  # noqa: E402, F401
from backend.schemas.persona import SYSTEM_PROMPT_MAX_LENGTH  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402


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


@pytest.fixture
def regular_user(db):
    auth = AuthService(db)
    user = auth.create_user(
        email="user@test.com",
        password="correctpass",
        display_name="Test User",
        role="user",
    )
    token = auth.create_session(user.id)
    return user, token


class TestSystemPromptMaxLength:
    def test_limit_is_defined(self):
        assert SYSTEM_PROMPT_MAX_LENGTH >= 4096

    def test_admin_create_rejects_prompt_over_limit(self, client, admin_user):
        _, token = admin_user
        response = client.post(
            "/api/admin/personas",
            json={
                "name": "Too Long",
                "system_prompt": "x" * (SYSTEM_PROMPT_MAX_LENGTH + 1),
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 422

    def test_admin_create_accepts_prompt_at_limit(self, client, admin_user):
        _, token = admin_user
        response = client.post(
            "/api/admin/personas",
            json={
                "name": "At Limit",
                "system_prompt": "x" * SYSTEM_PROMPT_MAX_LENGTH,
            },
            cookies={"session_token": token},
        )
        assert response.status_code == 201
        assert len(response.json()["system_prompt"]) == SYSTEM_PROMPT_MAX_LENGTH

    def test_admin_update_rejects_prompt_over_limit(self, client, admin_user):
        _, token = admin_user
        created = client.post(
            "/api/admin/personas",
            json={"name": "Editable", "system_prompt": "short"},
            cookies={"session_token": token},
        ).json()
        response = client.patch(
            f"/api/admin/personas/{created['id']}",
            json={"system_prompt": "y" * (SYSTEM_PROMPT_MAX_LENGTH + 1)},
            cookies={"session_token": token},
        )
        assert response.status_code == 422

    def test_non_admin_cannot_create_system_persona(self, client, regular_user):
        _, token = regular_user
        response = client.post(
            "/api/admin/personas",
            json={"name": "Nope", "system_prompt": "secret"},
            cookies={"session_token": token},
        )
        assert response.status_code == 403
