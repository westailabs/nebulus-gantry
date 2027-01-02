"""Startup evidence and account-creation safety integration tests."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import dependencies
from backend.database import Base
from backend.chat_schema import migrate_chat_integrity
from backend.main import app
from backend.models.pending_vector_cleanup import PendingVectorCleanup
from backend.models.user import User
from backend.services import chroma_pool
from backend.services import vector_quarantine
from backend.services.auth_service import AuthService, hash_password
from backend.services.vector_quarantine import retry_vector_cleanups


class Collection:
    def __init__(self, client, name):
        self.client = client
        self.name = name
        self.metadata = {}
        self.fail = False

    def modify(self, *, name, metadata):
        if self.fail:
            raise RuntimeError("private Chroma error")
        del self.client.collections[self.name]
        self.name = name
        self.metadata = metadata
        self.client.collections[name] = self


class Chroma:
    def __init__(self, *names):
        self.collections = {name: Collection(self, name) for name in names}
        self.fail_scan = False

    def list_collections(self, *, limit, offset):
        if self.fail_scan:
            raise RuntimeError("private Chroma error")
        return list(self.collections.values())[offset:offset + limit]

    def get_collection(self, *, name):
        return self.collections[name]


@pytest.fixture
def application_db(monkeypatch, tmp_path):
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(dependencies, "engine", engine)
    monkeypatch.setattr(dependencies, "SessionLocal", factory)
    monkeypatch.setattr(dependencies, "DATA_DIR", tmp_path)
    monkeypatch.setattr(dependencies, "_user_creation_ready", False)

    def override_db():
        yield from _get_session(factory)

    app.dependency_overrides[dependencies.get_db] = override_db
    yield engine, factory, tmp_path
    app.dependency_overrides.pop(dependencies.get_db, None)
    engine.dispose()


def _get_session(factory):
    with factory() as session:
        yield session


def test_startup_scans_then_queues_orphan_and_retries(application_db, monkeypatch):
    engine, factory, graph_dir = application_db
    (graph_dir / "user_90_graph.json.quarantine-123").touch()
    chroma = Chroma("user_1_messages", "user_120_documents")
    orphan = chroma.collections["user_120_documents"]
    orphan.fail = True
    monkeypatch.setattr(chroma_pool, "get_chroma_client", lambda: chroma)
    with factory.begin() as db:
        db.add(User(id=1, email="live@example.com", password_hash="x", display_name="Live"))
        db.add(PendingVectorCleanup(collection_name="user_1_messages", user_id=1))

    with TestClient(app):
        with factory() as db:
            assert db.get(PendingVectorCleanup, "user_120_documents") is not None
            new_user = AuthService(db).create_user("new@example.com", "password", "New")
            assert new_user.id > 120
        orphan.fail = False
        retry_vector_cleanups(engine, chroma)
        with factory() as db:
            assert db.get(PendingVectorCleanup, "user_120_documents") is None
            assert db.get(PendingVectorCleanup, "user_1_messages") is not None
        assert "user_1_messages" in chroma.collections
        assert any(name.startswith("quarantine_120_documents_") for name in chroma.collections)


def test_chat_orphans_are_quarantined_before_user_rebuild(application_db, monkeypatch):
    engine, _factory, _graph_dir = application_db
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("DROP TABLE messages"))
        conn.execute(text("DROP TABLE conversations"))
        conn.execute(text("DROP TABLE users"))
        conn.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR NOT NULL, "
            "password_hash VARCHAR NOT NULL, display_name VARCHAR NOT NULL)"
        ))
        conn.execute(text(
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
            "title VARCHAR NOT NULL, pinned BOOLEAN NOT NULL, created_at DATETIME, "
            "updated_at DATETIME, document_scope TEXT, persona_id INTEGER, "
            "FOREIGN KEY(user_id) REFERENCES users(id))"
        ))
        conn.execute(text(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL, "
            "role VARCHAR NOT NULL, content TEXT NOT NULL, sources TEXT, created_at DATETIME)"
        ))
        conn.execute(text(
            "INSERT INTO conversations (id, user_id, title, pinned) VALUES (1, 900, 'orphan', 0)"
        ))
        conn.execute(text(
            "INSERT INTO messages (id, conversation_id, role, content) "
            "VALUES (1, 1, 'user', 'orphan'), (2, 999, 'user', 'orphan')"
        ))
    migrate_chat_integrity(engine)
    monkeypatch.setattr(chroma_pool, "get_chroma_client", lambda: Chroma())
    with TestClient(app):
        dependencies.require_user_creation_ready()
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert conn.execute(text("SELECT count(*) FROM orphaned_conversations")).scalar() == 1
            assert conn.execute(text("SELECT count(*) FROM orphaned_messages")).scalar() == 2
            assert "AUTOINCREMENT" in conn.execute(text(
                "SELECT sql FROM sqlite_master WHERE name='users'"
            )).scalar().upper()


@pytest.mark.parametrize("failure", ["missing", "scan", "migration", "queue"])
def test_startup_failure_blocks_user_creation_and_preserves_login(
    application_db, monkeypatch, caplog, failure
):
    _engine, factory, _graph_dir = application_db
    chroma = Chroma()
    chroma.fail_scan = failure == "scan"
    monkeypatch.setattr(
        chroma_pool, "get_chroma_client", lambda: None if failure == "missing" else chroma
    )

    def fail(*args, **kwargs):
        raise RuntimeError("private Chroma error")

    if failure == "migration":
        monkeypatch.setattr(dependencies, "migrate_user_id_autoincrement", fail)
    if failure == "queue":
        monkeypatch.setattr(vector_quarantine, "quarantine_orphaned_collections", fail)
    with factory.begin() as db:
        db.add(User(
            id=1, email="admin@example.com", password_hash=hash_password("password"),
            display_name="Admin", role="admin",
        ))

    with TestClient(app) as client:
        with factory() as db:
            assert AuthService(db).authenticate("admin@example.com", "password") is not None
            with pytest.raises(dependencies.UserCreationUnavailable):
                AuthService(db).create_user("new@example.com", "password", "New")
            assert db.query(User).count() == 1
        response = client.post(
            "/api/auth/login", json={"email": "admin@example.com", "password": "password"}
        )
        assert response.status_code == 200
        response = client.post("/api/admin/users", json={
            "email": "new@example.com", "password": "password", "display_name": "New"
        })
        assert response.status_code == 503
    assert "private Chroma error" not in caplog.text


def test_restart_retries_evidence_scan(application_db, monkeypatch):
    _engine, factory, _graph_dir = application_db
    current = [None]
    monkeypatch.setattr(chroma_pool, "get_chroma_client", lambda: current[0])
    with TestClient(app):
        with pytest.raises(dependencies.UserCreationUnavailable):
            dependencies.require_user_creation_ready()
    current[0] = Chroma("user_200_messages")
    with TestClient(app):
        with factory() as db:
            user = AuthService(db).create_user("restart@example.com", "password", "Restart")
            assert user.id > 200
    with pytest.raises(dependencies.UserCreationUnavailable):
        dependencies.require_user_creation_ready()
