"""Tests for per-user preferences and default persona selection."""
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db, migrate_ensure_user_preferences_table  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.models.session import Session  # noqa: E402, F401
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.persona import Persona  # noqa: E402, F401
from backend.models.user_preference import UserPreference  # noqa: E402, F401
from backend.schemas.preferences import UserPreferencesUpdate  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.chat_service import ChatService  # noqa: E402
from backend.services.persona_service import PersonaService  # noqa: E402
from backend.services.preference_service import PreferenceService  # noqa: E402


@pytest.fixture(autouse=True)
def setup_db():
    """Create an isolated in-memory database for each test."""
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


def _make_user(db, email: str = "alice@example.com", role: str = "user"):
    auth = AuthService(db)
    user = auth.create_user(
        email=email,
        password="testpass",
        display_name=email.split("@")[0].capitalize(),
        role=role,
    )
    token = auth.create_session(user.id)
    return user, token


class TestPreferenceService:
    def test_unset_preferences_are_empty(self, db):
        user, _ = _make_user(db)
        prefs = PreferenceService(db).get_preferences(user.id)
        assert prefs.default_persona_id is None
        assert prefs.theme is None

    def test_set_system_persona_as_default(self, db):
        user, _ = _make_user(db)
        persona = PersonaService(db).create_persona(
            None, "General Assistant", "Helpful", is_default=False
        )
        prefs = PreferenceService(db).update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=persona.id)
        )
        assert prefs.default_persona_id == persona.id

    def test_set_own_persona_as_default(self, db):
        user, _ = _make_user(db)
        persona = PersonaService(db).create_persona(user.id, "Mine", "Prompt")
        prefs = PreferenceService(db).update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=persona.id)
        )
        assert prefs.default_persona_id == persona.id

    def test_rejects_other_users_persona(self, db):
        user_a, _ = _make_user(db, "a@example.com")
        user_b, _ = _make_user(db, "b@example.com")
        persona = PersonaService(db).create_persona(user_a.id, "Private", "Prompt")
        with pytest.raises(ValueError, match="not available"):
            PreferenceService(db).update_preferences(
                user_b.id, UserPreferencesUpdate(default_persona_id=persona.id)
            )

    def test_rejects_missing_persona(self, db):
        user, _ = _make_user(db)
        with pytest.raises(ValueError, match="not available"):
            PreferenceService(db).update_preferences(
                user.id, UserPreferencesUpdate(default_persona_id=9999)
            )

    def test_deleted_persona_falls_back(self, db):
        user, _ = _make_user(db)
        svc = PersonaService(db)
        system = svc.create_persona(None, "Dealership Analyst", "Dealer", is_default=True)
        mine = svc.create_persona(user.id, "Mine", "Prompt")
        prefs = PreferenceService(db)
        prefs.update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=mine.id)
        )
        svc.delete_persona(mine.id, user.id)

        assert prefs.get_preferences(user.id).default_persona_id is None
        started = prefs.resolve_starting_persona(user.id)
        assert started is not None
        assert started.id == system.id

    def test_clearing_preference_uses_system_default(self, db):
        user, _ = _make_user(db)
        svc = PersonaService(db)
        system = svc.create_persona(None, "Dealership Analyst", "Dealer", is_default=True)
        general = svc.create_persona(None, "General Assistant", "Helpful")
        prefs = PreferenceService(db)
        prefs.update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=general.id)
        )
        prefs.update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=None)
        )
        started = prefs.resolve_starting_persona(user.id)
        assert started is not None
        assert started.id == system.id


class TestNewConversationUsesUserDefault:
    def test_new_chat_uses_user_default_persona(self, db):
        user, _ = _make_user(db)
        svc = PersonaService(db)
        svc.create_persona(None, "Dealership Analyst", "Dealer", is_default=True)
        general = svc.create_persona(None, "General Assistant", "Helpful")
        PreferenceService(db).update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=general.id)
        )

        conv = ChatService(db).create_conversation(user.id)
        assert conv.persona_id == general.id
        assert conv.persona_name == "General Assistant"

    def test_new_chat_falls_back_when_preference_unset(self, db):
        user, _ = _make_user(db)
        default = PersonaService(db).create_persona(
            None, "Dealership Analyst", "Dealer", is_default=True
        )
        conv = ChatService(db).create_conversation(user.id)
        assert conv.persona_id == default.id

    def test_changing_persona_in_chat_still_works(self, db):
        user, _ = _make_user(db)
        svc = PersonaService(db)
        default = svc.create_persona(
            None, "Dealership Analyst", "Dealer", is_default=True
        )
        other = svc.create_persona(None, "General Assistant", "Helpful")
        PreferenceService(db).update_preferences(
            user.id, UserPreferencesUpdate(default_persona_id=default.id)
        )
        chat = ChatService(db)
        conv = chat.create_conversation(user.id)
        updated = svc.set_conversation_persona(conv.id, other.id, user.id)
        assert updated is not None
        assert updated.persona_id == other.id


class TestPreferenceRoutes:
    def test_get_requires_auth(self, client):
        response = client.get("/api/preferences")
        assert response.status_code == 401

    def test_get_and_patch_default_persona(self, client, db):
        user, token = _make_user(db)
        persona = PersonaService(db).create_persona(
            None, "General Assistant", "Helpful"
        )
        empty = client.get("/api/preferences", cookies={"session_token": token})
        assert empty.status_code == 200
        assert empty.json()["default_persona_id"] is None
        assert empty.json()["theme"] is None

        saved = client.patch(
            "/api/preferences",
            json={"default_persona_id": persona.id},
            cookies={"session_token": token},
        )
        assert saved.status_code == 200
        assert saved.json()["default_persona_id"] == persona.id

        created = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        )
        assert created.status_code == 200
        assert created.json()["persona_id"] == persona.id

    def test_patch_rejects_persona_id_above_64_bits(self, client, db):
        _, token = _make_user(db)
        response = client.patch(
            "/api/preferences",
            json={"default_persona_id": 2**63},
            cookies={"session_token": token},
        )
        assert response.status_code in (400, 422)

    def test_patch_rejects_invisible_persona(self, client, db):
        _, token_a = _make_user(db, "a@example.com")
        user_b, token_b = _make_user(db, "b@example.com")
        private = PersonaService(db).create_persona(
            user_b.id, "Secret", "Prompt"
        )
        # token_a belongs to the other user; private is owned by user_b
        response = client.patch(
            "/api/preferences",
            json={"default_persona_id": private.id},
            cookies={"session_token": token_a},
        )
        assert response.status_code == 400
        # Owner can select it
        ok = client.patch(
            "/api/preferences",
            json={"default_persona_id": private.id},
            cookies={"session_token": token_b},
        )
        assert ok.status_code == 200
        assert user_b.id is not None

    def test_patch_theme_without_changing_persona(self, client, db):
        user, token = _make_user(db)
        persona = PersonaService(db).create_persona(
            None, "General Assistant", "Helpful"
        )
        client.patch(
            "/api/preferences",
            json={"default_persona_id": persona.id},
            cookies={"session_token": token},
        )
        saved = client.patch(
            "/api/preferences",
            json={"theme": "cyberpunk"},
            cookies={"session_token": token},
        )
        assert saved.status_code == 200
        assert saved.json()["theme"] == "cyberpunk"
        assert saved.json()["default_persona_id"] == persona.id
        assert user.id is not None

    def test_patch_accepts_railscasts_and_grok_bot_themes(self, client, db):
        _, token = _make_user(db)
        for theme in ("railscasts", "grok-bot"):
            saved = client.patch(
                "/api/preferences",
                json={"theme": theme},
                cookies={"session_token": token},
            )
            assert saved.status_code == 200
            assert saved.json()["theme"] == theme

    def test_patch_rejects_unknown_theme(self, client, db):
        _, token = _make_user(db)
        response = client.patch(
            "/api/preferences",
            json={"theme": "not-a-theme"},
            cookies={"session_token": token},
        )
        assert response.status_code == 422


class TestAdminDeleteUserWithPreferences:
    def test_delete_user_who_has_preferences(self, client, db):
        _, admin_token = _make_user(db, "admin@example.com", role="admin")
        user, user_token = _make_user(db, "prefs@example.com")
        user_id = user.id
        persona = PersonaService(db).create_persona(
            None, "General Assistant", "Helpful"
        )
        saved = client.patch(
            "/api/preferences",
            json={"default_persona_id": persona.id},
            cookies={"session_token": user_token},
        )
        assert saved.status_code == 200
        assert (
            db.query(UserPreference)
            .filter(UserPreference.user_id == user_id)
            .first()
            is not None
        )

        response = client.delete(
            f"/api/admin/users/{user_id}",
            cookies={"session_token": admin_token},
        )
        assert response.status_code == 200
        db.expire_all()
        assert db.query(User).filter(User.id == user_id).first() is None
        assert (
            db.query(UserPreference)
            .filter(UserPreference.user_id == user_id)
            .first()
            is None
        )


class TestUserPreferencesMigration:
    def test_creates_missing_table(self):
        engine = create_engine("sqlite:///:memory:")
        migrate_ensure_user_preferences_table(engine)
        inspector = inspect(engine)
        assert "user_preferences" in inspector.get_table_names()
        columns = {c["name"] for c in inspector.get_columns("user_preferences")}
        assert {"user_id", "settings", "updated_at"} <= columns
        migrate_ensure_user_preferences_table(engine)
        engine.dispose()

    def test_adds_settings_column_when_missing(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.connect() as conn:
            conn.execute(
                text(
                    "CREATE TABLE user_preferences ("
                    "user_id INTEGER PRIMARY KEY)"
                )
            )
            conn.commit()
        migrate_ensure_user_preferences_table(engine)
        columns = {c["name"] for c in inspect(engine).get_columns("user_preferences")}
        assert "settings" in columns
        assert "updated_at" in columns
        engine.dispose()
