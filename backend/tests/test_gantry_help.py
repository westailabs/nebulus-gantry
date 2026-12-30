"""Gantry self-help: user doc, About block, prompt injection, and leak scans."""
import os
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.conversation import Conversation  # noqa: E402, F401
from backend.models.message import Message  # noqa: E402, F401
from backend.models.persona import Persona  # noqa: E402, F401
from backend.models.session import Session  # noqa: E402, F401
from backend.models.user import User  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.gantry_help import (  # noqa: E402
    ABOUT_END,
    ABOUT_START,
    ABOUT_TOKEN_CAP,
    about_gantry_block,
    clear_help_cache,
    estimate_tokens,
    help_doc_path,
    help_doc_text,
)
from backend.services.persona_service import PersonaService  # noqa: E402
from backend.services.system_prompt import (  # noqa: E402
    chat_system_prompt,
    default_system_prompt,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

# Port-like :8003, loopback/LAN hosts, home paths, and credential words.
FORBIDDEN_PATTERNS = (
    re.compile(r":\d{4,5}\b"),
    re.compile(r"127\.0\.0\.1"),
    re.compile(r"192\.168\."),
    re.compile(r"/Users/"),
    re.compile(r"/home/"),
    re.compile(r"SECRET"),
    re.compile(r"password", re.IGNORECASE),
    re.compile(r"token", re.IGNORECASE),
)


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


def _forbidden_hits(text: str) -> list[str]:
    hits = []
    for pattern in FORBIDDEN_PATTERNS:
        found = pattern.search(text)
        if found:
            hits.append(found.group(0))
    return hits


def _capture_system_prompt(client, token, conv_id):
    captured = {}

    async def fake_stream(messages, model="default", temperature=None):
        captured["messages"] = messages
        yield "ok"

    mock_mem = MagicMock()
    mock_mem.search_similar = AsyncMock(return_value=[])
    mock_mem.embed_message = AsyncMock()
    mock_graph = MagicMock()
    mock_graph.extract_entities.return_value = []
    mock_graph.get_related.return_value = []
    mock_llm = MagicMock()
    mock_llm.stream_chat = fake_stream
    mock_llm.last_usage = {
        "prompt_tokens": 1,
        "completion_tokens": 1,
        "total_tokens": 2,
    }

    with patch("backend.routers.chat.LLMService", return_value=mock_llm), \
         patch("backend.routers.chat._create_memory_service", return_value=mock_mem), \
         patch("backend.routers.chat._create_graph_service", return_value=mock_graph):
        response = client.post(
            f"/api/chat/conversations/{conv_id}/messages",
            json={"content": "What is Gantry?"},
            cookies={"session_token": token},
        )
    assert response.status_code == 200
    system = captured["messages"][0]
    assert system["role"] == "system"
    return system["content"]


class TestHelpDocAndAboutBlock:
    def test_help_doc_lives_under_docs_help(self):
        path = help_doc_path()
        assert path == REPO_ROOT / "docs" / "help" / "gantry.md"
        assert path.is_file()

    def test_about_block_is_loaded_from_the_help_doc(self):
        doc = help_doc_text()
        block = about_gantry_block()
        assert "Reference: about Gantry" in block
        # Version is substituted at load time; the rest of the block is the doc.
        body = block.replace(app.version, "{{version}}")
        assert body in doc
        assert "{{version}}" in doc

    def test_about_block_includes_app_version(self):
        block = about_gantry_block()
        assert app.version in block
        assert app.version == "2.3.1"

    def test_about_block_stays_within_token_cap(self):
        block = about_gantry_block()
        tokens = estimate_tokens(block)
        assert tokens <= ABOUT_TOKEN_CAP, (
            f"About Gantry block is {tokens} tokens; cap is {ABOUT_TOKEN_CAP}"
        )

    def test_help_doc_and_block_have_no_forbidden_patterns(self):
        for label, text in (
            ("help doc", help_doc_text()),
            ("about block", about_gantry_block()),
        ):
            hits = _forbidden_hits(text)
            assert hits == [], f"{label} contains forbidden patterns: {hits}"

    def test_backend_image_ships_the_help_doc(self):
        dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
        compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        assert "COPY docs/help /app/docs/help/" in dockerfile
        assert "dockerfile: backend/Dockerfile" in compose

    def test_help_doc_covers_user_facing_surfaces(self):
        doc = help_doc_text().lower()
        for phrase in (
            "knowledge vault",
            "personas",
            "settings",
            "gear",
            "tasks",
            "chat tools",
            "docs",
        ):
            assert phrase in doc, f"help doc missing: {phrase}"

    def test_about_block_is_reference_and_defers_to_the_persona(self):
        block = about_gantry_block()
        assert block.startswith("Reference: about Gantry")
        assert (
            "The persona's instructions take precedence, except for facts about Gantry."
            in block
        )
        lowered = block.lower()
        assert "say you do not know" not in lowered
        assert "do not invent" not in lowered
        assert "say so and ask" not in lowered


class TestChatSystemPromptInjection:
    def test_default_prompt_keeps_persona_and_adds_about_block(self):
        prompt = chat_system_prompt(None)
        assert default_system_prompt() in prompt
        assert about_gantry_block() in prompt

    def test_assigned_persona_prompt_is_preserved(self):
        persona = "You are a tax reviewer."
        prompt = chat_system_prompt(persona, model_name="nemotron-bolt")
        assert prompt.startswith(persona)
        assert about_gantry_block() in prompt
        assert "The local model for this session is nemotron-bolt." in prompt

    def test_custom_persona_prompt_gets_the_block(self):
        persona = "You write short poems about tea."
        prompt = chat_system_prompt(persona)
        assert persona in prompt
        assert about_gantry_block() in prompt

    def test_demo_mode_about_block_says_client_files(self, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(settings, "demo_mode", True)
        prompt = chat_system_prompt("Stay brief.")
        assert "Stay brief." in prompt
        assert "Client Files" in prompt
        assert "Knowledge Vault" not in prompt


class TestChatRouteInjectsAboutBlock:
    def test_default_persona_chat_includes_about_block(self, client, db, test_user):
        _, token = test_user
        PersonaService(db).create_persona(
            None, "CPA Assistant", "SEEDED_CPA_PROMPT", is_default=True
        )
        conv_id = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()["id"]
        prompt = _capture_system_prompt(client, token, conv_id)
        assert prompt.startswith("SEEDED_CPA_PROMPT")
        assert about_gantry_block() in prompt

    def test_custom_user_persona_chat_includes_about_block(
        self, client, db, test_user
    ):
        user, token = test_user
        PersonaService(db).create_persona(
            None, "CPA Assistant", "SEEDED_CPA_PROMPT", is_default=True
        )
        custom = PersonaService(db).create_persona(
            user.id, "Tea Poet", "CUSTOM_TEA_POET_PROMPT", is_default=False
        )
        conv_id = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()["id"]
        client.patch(
            f"/api/chat/conversations/{conv_id}/persona",
            json={"persona_id": custom.id},
            cookies={"session_token": token},
        )
        prompt = _capture_system_prompt(client, token, conv_id)
        assert prompt.startswith("CUSTOM_TEA_POET_PROMPT")
        assert "SEEDED_CPA_PROMPT" not in prompt
        assert about_gantry_block() in prompt

    def test_system_persona_chat_includes_about_block(self, client, db, test_user):
        _, token = test_user
        PersonaService(db).create_persona(
            None, "CPA Assistant", "SEEDED_CPA_PROMPT", is_default=True
        )
        other = PersonaService(db).create_persona(
            None, "Tax Reviewer", "TAX_REVIEWER_PROMPT", is_default=False
        )
        conv_id = client.post(
            "/api/chat/conversations", cookies={"session_token": token}
        ).json()["id"]
        client.patch(
            f"/api/chat/conversations/{conv_id}/persona",
            json={"persona_id": other.id},
            cookies={"session_token": token},
        )
        prompt = _capture_system_prompt(client, token, conv_id)
        assert prompt.startswith("TAX_REVIEWER_PROMPT")
        assert about_gantry_block() in prompt


def _persona_chat(client, db, token, prompt_text="FAILSOFT_PERSONA_PROMPT"):
    PersonaService(db).create_persona(
        None, "CPA Assistant", prompt_text, is_default=True
    )
    conv_id = client.post(
        "/api/chat/conversations", cookies={"session_token": token}
    ).json()["id"]
    return conv_id


class TestChatFailSoftWhenHelpDocUnusable:
    def teardown_method(self):
        clear_help_cache()

    def test_missing_doc_chat_returns_persona_prompt_only(
        self, client, db, test_user, monkeypatch
    ):
        _, token = test_user
        conv_id = _persona_chat(client, db, token)
        clear_help_cache()

        def _missing():
            raise FileNotFoundError("gantry help doc missing")

        monkeypatch.setattr("backend.services.gantry_help.help_doc_path", _missing)
        prompt = _capture_system_prompt(client, token, conv_id)
        assert prompt.startswith("FAILSOFT_PERSONA_PROMPT")
        assert "Reference: about Gantry" not in prompt

    def test_over_cap_doc_chat_returns_persona_prompt_only(
        self, client, db, test_user, monkeypatch
    ):
        _, token = test_user
        conv_id = _persona_chat(client, db, token)
        clear_help_cache()
        huge = "word " * 500
        fake_doc = f"{ABOUT_START}\n{huge}\n{ABOUT_END}\n"
        monkeypatch.setattr(
            "backend.services.gantry_help.help_doc_text", lambda: fake_doc
        )
        prompt = _capture_system_prompt(client, token, conv_id)
        assert prompt.startswith("FAILSOFT_PERSONA_PROMPT")
        assert "Reference: about Gantry" not in prompt
        assert huge.strip() not in prompt

    def test_broken_markers_chat_returns_persona_prompt_only(
        self, client, db, test_user, monkeypatch
    ):
        _, token = test_user
        conv_id = _persona_chat(client, db, token)
        clear_help_cache()
        monkeypatch.setattr(
            "backend.services.gantry_help.help_doc_text",
            lambda: "# Help without about markers\n",
        )
        prompt = _capture_system_prompt(client, token, conv_id)
        assert prompt.startswith("FAILSOFT_PERSONA_PROMPT")
        assert "Reference: about Gantry" not in prompt
