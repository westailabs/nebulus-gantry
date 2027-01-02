"""Hypothesis sequences that re-check docs/security/invariants.md after each step."""
import os
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastapi.testclient import TestClient  # noqa: E402
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.conversation import Conversation  # noqa: E402
from backend.models.document import Document  # noqa: E402
from backend.models.message import Message  # noqa: E402
from backend.models.persona import Persona  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402
import backend.models  # noqa: E402, F401

ACTIONS = (
    "create",
    "send",
    "stream",
    "delete_mid_send",
    "delete_then_create",
    "two_tabs_pin",
    "export",
    "search",
    "pin",
    "scope",
    "persona",
    "cross_read",
)


def _make_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    db = SessionLocal()
    auth = AuthService(db)
    users = []
    for email in ("inv-a@example.com", "inv-b@example.com"):
        user = auth.create_user(
            email=email,
            password="correctpass",
            display_name=email,
            role="user",
        )
        token = auth.create_session(user.id)
        persona = Persona(
            user_id=user.id,
            name=f"{email}-persona",
            system_prompt="Stay in character.",
        )
        document = Document(
            user_id=user.id,
            filename=f"{email}.txt",
            content_type="txt",
            file_size=4,
            status="ready",
        )
        db.add_all([persona, document])
        db.commit()
        conv = Conversation(user_id=user.id, title=f"{email} seed", pinned=False)
        db.add(conv)
        db.commit()
        db.add(
            Message(
                conversation_id=conv.id,
                role="user",
                content=f"seed from {user.id}",
            )
        )
        db.commit()
        users.append(
            {
                "id": user.id,
                "token": token,
                "persona_id": persona.id,
                "document_id": document.id,
                "conversations": [conv.id],
            }
        )
    db.close()
    return engine, SessionLocal, users


def _close_env(engine):
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _cookies(user):
    return {"session_token": user["token"]}


async def _fake_stream(messages, model="default", temperature=None):
    yield "ok"


def _llm_patches():
    mock_mem = MagicMock()
    mock_mem.search_similar = AsyncMock(return_value=[])
    mock_graph = MagicMock()
    mock_graph.extract_entities.return_value = []
    mock_graph.get_related.return_value = []
    mock_llm = MagicMock()
    mock_llm.stream_chat = _fake_stream
    mock_llm.last_usage = {}
    return (
        patch("backend.routers.chat.LLMService", return_value=mock_llm),
        patch("backend.routers.chat._create_memory_service", return_value=mock_mem),
        patch("backend.routers.chat._create_graph_service", return_value=mock_graph),
    )


def _check_invariants(
    session,
    users,
    seen_conversation_ids,
    seen_message_ids,
    deleted_conversation_ids,
    deleted_message_ids,
):
    conversations = session.query(Conversation).all()
    messages = session.query(Message).all()
    live_conv_ids = {conv.id for conv in conversations}
    live_msg_ids = {msg.id for msg in messages}

    # Rule 3: no orphaned messages.
    for message in messages:
        assert message.conversation_id in live_conv_ids

    # Rule 2: deleted IDs are not reused.
    assert live_conv_ids.isdisjoint(deleted_conversation_ids)
    assert live_msg_ids.isdisjoint(deleted_message_ids)
    deleted_conversation_ids.update(seen_conversation_ids - live_conv_ids)
    deleted_message_ids.update(seen_message_ids - live_msg_ids)
    seen_conversation_ids.update(live_conv_ids)
    seen_message_ids.update(live_msg_ids)

    owners = {user["id"] for user in users}
    for conv in conversations:
        assert conv.user_id in owners


def _assert_search_isolation(client, session, users):
    """Rule 1: search hits must belong to the caller."""
    for user in users:
        owned = {
            row.id
            for row in session.query(Conversation).filter(
                Conversation.user_id == user["id"]
            )
        }
        response = client.get("/api/chat/search?q=from", cookies=_cookies(user))
        assert response.status_code == 200
        for item in response.json()["results"]:
            assert item["conversation_id"] in owned


def _cross_user_checks(client, users):
    a, b = users
    for conv_id in list(a["conversations"]):
        for path, method, payload in (
            (f"/api/chat/conversations/{conv_id}", "get", None),
            (f"/api/chat/conversations/{conv_id}/export?format=json", "get", None),
            (f"/api/chat/conversations/{conv_id}/pin", "patch", None),
            (
                f"/api/chat/conversations/{conv_id}/document-scope",
                "patch",
                {"document_scope": []},
            ),
            (
                f"/api/chat/conversations/{conv_id}/persona",
                "patch",
                {"persona_id": None},
            ),
        ):
            if method == "get":
                response = client.get(path, cookies=_cookies(b))
            else:
                response = client.patch(path, json=payload, cookies=_cookies(b))
            assert response.status_code == 404
    doc = client.get(
        f"/api/documents/{a['document_id']}",
        cookies=_cookies(b),
    )
    assert doc.status_code == 404
    persona = client.patch(
        f"/api/personas/{a['persona_id']}",
        json={"name": "stolen"},
        cookies=_cookies(b),
    )
    assert persona.status_code in (403, 404)


def _ensure_conversation(client, actor, action):
    if action in ("create", "cross_read"):
        return actor["conversations"][-1] if actor["conversations"] else None
    if not actor["conversations"]:
        response = client.post("/api/chat/conversations", cookies=_cookies(actor))
        actor["conversations"].append(response.json()["id"])
    return actor["conversations"][-1]


def _apply(client, users, actor_idx, action):
    actor = users[actor_idx]
    other = users[1 - actor_idx]
    cookies = _cookies(actor)
    conv_id = _ensure_conversation(client, actor, action)
    handlers = {
        "create": lambda: _action_create(client, actor),
        "send": lambda: _action_send(client, actor, conv_id, "send"),
        "stream": lambda: _action_send(client, actor, conv_id, "stream"),
        "delete_mid_send": lambda: _action_delete_mid_send(client, actor, conv_id),
        "delete_then_create": lambda: _action_delete_then_create(
            client, actor, other, conv_id
        ),
        "two_tabs_pin": lambda: _action_two_tabs_pin(client, cookies, conv_id),
        "export": lambda: _action_export(client, cookies, other, conv_id),
        "search": lambda: _action_search(client, actor, cookies),
        "pin": lambda: _action_pin(client, cookies, conv_id),
        "scope": lambda: _action_scope(client, actor, cookies, conv_id),
        "persona": lambda: _action_persona(client, actor, cookies, conv_id),
        "cross_read": lambda: _cross_user_checks(client, users),
    }
    handlers[action]()


def _action_create(client, actor):
    response = client.post("/api/chat/conversations", cookies=_cookies(actor))
    assert response.status_code == 200
    actor["conversations"].append(response.json()["id"])


def _action_send(client, actor, conv_id, kind):
    if conv_id is None:
        return
    response = client.post(
        f"/api/chat/conversations/{conv_id}/messages",
        json={"content": f"{kind} from {actor['id']}"},
        cookies=_cookies(actor),
    )
    assert response.status_code in (200, 404)


def _action_delete_mid_send(client, actor, conv_id):
    if conv_id is None:
        return
    cookies = _cookies(actor)
    client.post(
        f"/api/chat/conversations/{conv_id}/messages",
        json={"content": "before delete"},
        cookies=cookies,
    )
    deleted = client.delete(f"/api/chat/conversations/{conv_id}", cookies=cookies)
    assert deleted.status_code == 200
    late = client.post(
        f"/api/chat/conversations/{conv_id}/messages",
        json={"content": "late"},
        cookies=cookies,
    )
    assert late.status_code == 404
    actor["conversations"] = [cid for cid in actor["conversations"] if cid != conv_id]


def _action_delete_then_create(client, actor, other, conv_id):
    if conv_id is None:
        return
    deleted = client.delete(
        f"/api/chat/conversations/{conv_id}",
        cookies=_cookies(actor),
    )
    assert deleted.status_code == 200
    actor["conversations"] = [cid for cid in actor["conversations"] if cid != conv_id]
    created = client.post("/api/chat/conversations", cookies=_cookies(other))
    assert created.status_code == 200
    new_id = created.json()["id"]
    assert new_id != conv_id
    other["conversations"].append(new_id)


def _action_two_tabs_pin(client, cookies, conv_id):
    if conv_id is None:
        return
    first = client.patch(f"/api/chat/conversations/{conv_id}/pin", cookies=cookies)
    second = client.patch(f"/api/chat/conversations/{conv_id}/pin", cookies=cookies)
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["pinned"] != second.json()["pinned"]


def _action_export(client, cookies, other, conv_id):
    if conv_id is None:
        return
    exported = client.get(
        f"/api/chat/conversations/{conv_id}/export?format=json",
        cookies=cookies,
    )
    assert exported.status_code == 200
    foreign = client.get(
        f"/api/chat/conversations/{conv_id}/export?format=json",
        cookies=_cookies(other),
    )
    assert foreign.status_code == 404


def _action_search(client, actor, cookies):
    found = client.get("/api/chat/search?q=from", cookies=cookies)
    assert found.status_code == 200
    owned_ids = set(actor["conversations"])
    for item in found.json()["results"]:
        assert item["conversation_id"] in owned_ids


def _action_pin(client, cookies, conv_id):
    if conv_id is None:
        return
    response = client.patch(f"/api/chat/conversations/{conv_id}/pin", cookies=cookies)
    assert response.status_code == 200


def _action_scope(client, actor, cookies, conv_id):
    if conv_id is None:
        return
    response = client.patch(
        f"/api/chat/conversations/{conv_id}/document-scope",
        json={"document_scope": [{"type": "document", "id": actor["document_id"]}]},
        cookies=cookies,
    )
    assert response.status_code == 200


def _action_persona(client, actor, cookies, conv_id):
    if conv_id is None:
        return
    response = client.patch(
        f"/api/chat/conversations/{conv_id}/persona",
        json={"persona_id": actor["persona_id"]},
        cookies=cookies,
    )
    assert response.status_code == 200


@settings(
    max_examples=15,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(
    steps=st.lists(
        st.tuples(st.integers(min_value=0, max_value=1), st.sampled_from(ACTIONS)),
        min_size=1,
        max_size=12,
    )
)
def test_random_chat_actions_preserve_invariants(steps):
    engine, SessionLocal, users = _make_env()
    seen_conversation_ids = set()
    seen_message_ids = set()
    deleted_conversation_ids = set()
    deleted_message_ids = set()
    client = TestClient(app)
    patches = _llm_patches()
    try:
        with patches[0], patches[1], patches[2]:
            for actor_idx, action in steps:
                session = SessionLocal()
                try:
                    _apply(client, users, actor_idx, action)
                    session.expire_all()
                    _check_invariants(
                        session,
                        users,
                        seen_conversation_ids,
                        seen_message_ids,
                        deleted_conversation_ids,
                        deleted_message_ids,
                    )
                    _cross_user_checks(client, users)
                    _assert_search_isolation(client, session, users)
                    fk = session.execute(text("PRAGMA foreign_keys")).scalar()
                    assert fk == 1
                finally:
                    session.close()
    finally:
        _close_env(engine)
