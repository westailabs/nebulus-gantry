import os
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.user_schema import (  # noqa: E402
    collect_user_id_evidence,
    migrate_user_id_autoincrement,
)
import backend.models  # noqa: E402, F401


def test_user_migration_seeds_autoincrement_from_audit_history(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("DROP TABLE users"))
        conn.execute(
            text(
                "CREATE TABLE users ("
                "id INTEGER NOT NULL PRIMARY KEY, email VARCHAR NOT NULL, "
                "password_hash VARCHAR NOT NULL, display_name VARCHAR NOT NULL, "
                "first_name VARCHAR, username VARCHAR, role VARCHAR, created_at DATETIME)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO users(id, email, password_hash, display_name, role) "
                "VALUES (1, 'live@example.com', 'x', 'Live', 'user'), "
                "(90, 'deleted@example.com', 'x', 'Deleted', 'user')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO sessions(user_id, token, expires_at, created_at) "
                "VALUES (1, 'live-session', '2030-01-01', '2027-01-01')"
            )
        )
        conn.execute(text("DELETE FROM users WHERE id=90"))
        conn.execute(
            text(
                "INSERT INTO audit_events(timestamp, user_id, action, resource_type, resource_id) "
                "VALUES (:now, 120, 'user.delete', 'user', 135), "
                "(:now, 'bad-id', 'test', 'user', 'not-numeric')"
            ),
            {"now": datetime.now(timezone.utc).isoformat()},
        )

    migrate_user_id_autoincrement(engine)
    with engine.connect() as conn:
        sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'")
        ).scalar()
        sequence = conn.execute(
            text("SELECT seq FROM sqlite_sequence WHERE name='users'")
        ).scalar()
        session_user = conn.execute(
            text("SELECT user_id FROM sessions WHERE token='live-session'")
        ).scalar()
        foreign_key_problems = conn.execute(text("PRAGMA foreign_key_check")).all()
    assert "AUTOINCREMENT" in sql.upper()
    assert sequence >= 135
    assert session_user == 1
    assert foreign_key_problems == []

    with Session(engine) as session:
        session.add(
            User(
                email="new@example.com",
                password_hash="x",
                display_name="New",
                role="user",
            )
        )
        session.commit()
        assert session.query(User).filter_by(email="new@example.com").one().id > 135
    engine.dispose()


def test_user_migration_is_idempotent_and_preserves_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            User(
                id=7,
                email="preserved@example.com",
                password_hash="x",
                display_name="Preserved",
                role="user",
            )
        )
        session.commit()

    migrate_user_id_autoincrement(engine)
    migrate_user_id_autoincrement(engine)
    with Session(engine) as session:
        assert session.query(User.id, User.email).one() == (7, "preserved@example.com")
    engine.dispose()


def test_rebuild_preserves_views_and_triggers(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE users"))
        conn.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR NOT NULL, "
            "password_hash VARCHAR NOT NULL, display_name VARCHAR NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO users VALUES (1, 'one@example.com', 'x', 'One')"
        ))
        conn.execute(text('CREATE VIEW "user view" AS SELECT id, email FROM users'))
        conn.execute(text(
            'CREATE VIEW nested AS SELECT id, email FROM "user view"'
        ))
        conn.execute(text(
            'CREATE TRIGGER "view trigger" INSTEAD OF DELETE ON "user view" '
            "BEGIN DELETE FROM users WHERE id=OLD.id; END"
        ))
        conn.execute(text(
            "CREATE TRIGGER session_trigger AFTER INSERT ON sessions BEGIN "
            'SELECT id FROM "user view"; END'
        ))
        conn.execute(text("CREATE INDEX custom_user_email ON users(email)"))

    migrate_user_id_autoincrement(engine)
    with engine.begin() as conn:
        assert conn.execute(text("SELECT * FROM nested")).all() == [
            (1, "one@example.com")
        ]
        assert conn.execute(text(
            "SELECT count(*) FROM sqlite_master WHERE name IN "
            "('view trigger', 'session_trigger', 'custom_user_email')"
        )).scalar() == 3
        conn.execute(text('DELETE FROM "user view" WHERE id=1'))
        assert conn.execute(text("SELECT count(*) FROM users")).scalar() == 0
    engine.dispose()


class EvidenceClient:
    def __init__(self, names, metadata=None):
        self.names = names
        self.metadata = metadata or {}

    def list_collections(self, *, limit, offset):
        return self.names[offset:offset + limit]

    def get_collection(self, *, name):
        return SimpleNamespace(metadata=self.metadata.get(name))


def test_evidence_collection_and_sequence(tmp_path):
    graph_dir = tmp_path / "graphs"
    graph_dir.mkdir()
    (graph_dir / "user_350_graph.json").touch()
    (graph_dir / "user_800_not_graph.json").touch()
    names = [f"unrelated_{i}" for i in range(100)] + [
        "user_250_other_kind", "quarantine_400_documents_abc", "renamed"
    ]
    client = EvidenceClient(
        names, {"renamed": {"gantry_quarantined_from": "user_500_messages"}}
    )
    ids = collect_user_id_evidence(chroma_client=client, graph_dir=graph_dir)
    assert ids == {250, 350, 400, 500}

    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    Base.metadata.create_all(engine)
    migrate_user_id_autoincrement(engine, evidence_user_ids=ids)
    migrate_user_id_autoincrement(engine, evidence_user_ids={300})
    with Session(engine) as session:
        user = User(email="new@example.com", password_hash="x", display_name="New")
        session.add(user)
        session.commit()
        assert user.id > 500
    engine.dispose()


def test_evidence_scan_failures_are_not_ignored(tmp_path):
    class BrokenClient:
        def list_collections(self, *, limit, offset):
            raise RuntimeError("unavailable")

    with pytest.raises(RuntimeError, match="unavailable"):
        collect_user_id_evidence(chroma_client=BrokenClient(), graph_dir=tmp_path)
    with pytest.raises(ValueError, match="working Chroma"):
        collect_user_id_evidence(chroma_client=None, graph_dir=tmp_path)
    with pytest.raises(NotADirectoryError):
        collect_user_id_evidence(
            chroma_client=EvidenceClient([]), graph_dir=__file__
        )
    with pytest.raises(ValueError, match="invalid user ID"):
        collect_user_id_evidence(
            chroma_client=EvidenceClient(["user_9223372036854775808_messages"]),
            graph_dir=tmp_path,
        )


def test_invalid_evidence_rolls_back_rebuild(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE users"))
        conn.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR NOT NULL, "
            "password_hash VARCHAR NOT NULL, display_name VARCHAR NOT NULL)"
        ))
        conn.execute(text("CREATE VIEW live_users AS SELECT id FROM users"))
    with pytest.raises(ValueError, match="invalid user ID evidence"):
        migrate_user_id_autoincrement(engine, evidence_user_ids=[-1])
    with engine.connect() as conn:
        sql = conn.execute(text(
            "SELECT sql FROM sqlite_master WHERE name='users'"
        )).scalar()
        assert "AUTOINCREMENT" not in sql.upper()
        assert conn.execute(text("SELECT * FROM live_users")).all() == []
    engine.dispose()


def test_pending_cleanup_ids_seed_sequence_without_external_evidence(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO pending_vector_cleanups (collection_name, user_id) "
            "VALUES ('user_650_messages', 650)"
        ))
    migrate_user_id_autoincrement(engine)
    with Session(engine) as session:
        user = User(email="new@example.com", password_hash="x", display_name="New")
        session.add(user)
        session.commit()
        assert user.id > 650
    engine.dispose()


@pytest.mark.parametrize(
    ("last_value", "is_called", "expected"), [(40, True, 800), (900, True, None)]
)
def test_postgresql_sequence_respects_all_high_water_marks(last_value, is_called, expected):  # noqa: C901
    class Result:
        def __init__(self, value):
            self.value = value

        def scalar(self):
            return self.value

        def first(self):
            return self.value

        def one(self):
            return self.value

        def __iter__(self):
            return iter(self.value)

    class Connection:
        def __init__(self):
            self.statements = []

        def execute(self, statement, params=None):
            sql = str(statement)
            self.statements.append((sql, params))
            if "to_regclass(" in sql:
                return Result("present")
            if "pg_get_serial_sequence" in sql:
                return Result("public.users_id_seq")
            if "FROM pg_sequence" in sql:
                return Result((1, 9223372036854775807, False, 1, '"public"."users_id_seq"'))
            if "SELECT last_value" in sql:
                return Result((last_value, is_called))
            if "MAX(id)" in sql:
                return Result(20)
            if "FROM audit_events" in sql:
                return Result([(None, "user", "600"), ("bad", "other", "900")])
            if "FROM pending_vector_cleanups" in sql:
                return Result([(800,)])
            return Result(None)

    connection = Connection()

    @contextmanager
    def transaction():
        yield connection

    engine = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), begin=transaction
    )
    migrate_user_id_autoincrement(engine, evidence_user_ids={500})
    updates = [params["value"] for sql, params in connection.statements if "setval" in sql]
    assert updates == ([] if expected is None else [expected])
    assert any("LOCK TABLE users" in sql for sql, _ in connection.statements)


@pytest.mark.parametrize("metadata", [
    (-1, 1000, False, 1, '"public"."users_id_seq"'),
    (1, 1000, True, 1, '"public"."users_id_seq"'),
    (1, 1000, False, 10, '"public"."users_id_seq"'),
])
def test_postgresql_rejects_unsafe_sequence(metadata):
    class Connection:
        def execute(self, statement, params=None):
            sql = str(statement)
            if "FROM pg_sequence" in sql:
                return SimpleNamespace(first=lambda: metadata)
            return SimpleNamespace(scalar=lambda: "public.users_id_seq")

    @contextmanager
    def transaction():
        yield Connection()

    engine = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), begin=transaction
    )
    with pytest.raises(RuntimeError, match="without cycling"):
        migrate_user_id_autoincrement(engine, evidence_user_ids={500})
