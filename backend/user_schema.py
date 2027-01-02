"""User ID integrity migration."""
from __future__ import annotations

from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateTable

from backend.models.user import User


def migrate_user_id_autoincrement(engine: Engine) -> None:
    """Prevent SQLite from reusing deleted user IDs, including known audit IDs."""
    if engine.dialect.name != "sqlite":
        return

    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("BEGIN")
        try:
            cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
            )
            row = cursor.fetchone()
            if row is None:
                raw.commit()
                return
            prior_sequence = 0
            if _table_exists(cursor, "sqlite_sequence"):
                cursor.execute("SELECT seq FROM sqlite_sequence WHERE name='users'")
                sequence_row = cursor.fetchone()
                if sequence_row and sequence_row[0] is not None:
                    prior_sequence = int(sequence_row[0])
            if "AUTOINCREMENT" not in (row[0] or "").upper():
                cursor.execute(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE tbl_name='users' AND type IN ('index', 'trigger') "
                    "AND sql IS NOT NULL"
                )
                objects = cursor.fetchall()
                ddl = str(CreateTable(User.__table__).compile(dialect=engine.dialect))
                ddl = ddl.replace("CREATE TABLE users (", "CREATE TABLE users_new (", 1)
                cursor.execute(ddl)
                existing = {
                    item[1] for item in cursor.execute("PRAGMA table_info(users)")
                }
                columns = [column.name for column in User.__table__.columns if column.name in existing]
                names = ", ".join(f'"{name}"' for name in columns)
                cursor.execute(
                    f"INSERT INTO users_new ({names}) SELECT {names} FROM users"
                )
                cursor.execute("DROP TABLE users")
                cursor.execute("ALTER TABLE users_new RENAME TO users")
                for _kind, _name, sql in objects:
                    cursor.execute(sql)

            high_water = max(prior_sequence, _max_known_user_id(cursor))
            cursor.execute("SELECT seq FROM sqlite_sequence WHERE name='users'")
            row = cursor.fetchone()
            if row is None:
                cursor.execute(
                    "INSERT INTO sqlite_sequence(name, seq) VALUES ('users', ?)",
                    (high_water,),
                )
            elif row[0] is None or int(row[0]) < high_water:
                cursor.execute(
                    "UPDATE sqlite_sequence SET seq=? WHERE name='users'",
                    (high_water,),
                )
            cursor.execute("PRAGMA foreign_key_check")
            problems = cursor.fetchall()
            if problems:
                raise RuntimeError(
                    f"foreign key check failed during user ID migration: {problems}"
                )
            raw.commit()
        except Exception:
            raw.rollback()
            raise
    finally:
        try:
            raw.cursor().execute("PRAGMA foreign_keys=ON")
        finally:
            raw.close()


def _max_known_user_id(cursor) -> int:
    cursor.execute("SELECT COALESCE(MAX(id), 0) FROM users")
    maximum = int(cursor.fetchone()[0] or 0)
    cursor.execute("SELECT seq FROM sqlite_sequence WHERE name='users'")
    row = cursor.fetchone()
    if row and row[0] is not None:
        maximum = max(maximum, int(row[0]))
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'")
    if cursor.fetchone():
        cursor.execute("SELECT user_id FROM audit_events WHERE user_id IS NOT NULL")
        for (user_id,) in cursor.fetchall():
            try:
                maximum = max(maximum, int(user_id))
            except (TypeError, ValueError):
                continue
        cursor.execute(
            "SELECT resource_id FROM audit_events "
            "WHERE resource_type='user' AND resource_id IS NOT NULL"
        )
        for (resource_id,) in cursor.fetchall():
            try:
                maximum = max(maximum, int(resource_id))
            except (TypeError, ValueError):
                continue
    return maximum


def _table_exists(cursor, name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    )
    return cursor.fetchone() is not None
