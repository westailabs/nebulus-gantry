import os
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.user_schema import migrate_user_id_autoincrement  # noqa: E402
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
