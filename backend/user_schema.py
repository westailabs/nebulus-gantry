"""User ID integrity migration."""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateTable
from sqlalchemy import text

from backend.models.user import User


_MAX_SQLITE_ID = (1 << 63) - 1
_USER_COLLECTION = re.compile(r"user_([0-9]+)_.+")
_QUARANTINED_COLLECTION = re.compile(r"quarantine_([0-9]+)_.+")
_USER_GRAPH = re.compile(r"user_([0-9]+)_graph(?:\..*)?")


def _named_user_id(name: str, pattern: re.Pattern) -> int | None:
    match = pattern.fullmatch(name)
    if not match:
        return None
    value = int(match.group(1))
    if not 0 < value <= _MAX_SQLITE_ID:
        raise ValueError(f"invalid user ID in evidence name: {name!r}")
    return value


def collect_user_id_evidence(*, chroma_client, graph_dir: str | Path) -> set[int]:
    """Collect IDs from Chroma and graph filenames; propagate scan failures.

    The caller must provide a working Chroma client and run this before allowing
    new users. Collection metadata also identifies renamed quarantined data.
    """
    if chroma_client is None:
        raise ValueError("a working Chroma client is required for user ID evidence")
    result: set[int] = set()
    offset = 0
    while True:
        collections = chroma_client.list_collections(limit=100, offset=offset)
        for item in collections:
            name = item if isinstance(item, str) else item.name
            user_id = (
                _named_user_id(name, _USER_COLLECTION)
                or _named_user_id(name, _QUARANTINED_COLLECTION)
            )
            if user_id is not None:
                result.add(user_id)
                continue
            collection = (
                chroma_client.get_collection(name=name)
                if isinstance(item, str) or not hasattr(item, "metadata")
                else item
            )
            metadata = collection.metadata or {}
            original = metadata.get("gantry_quarantined_from")
            if isinstance(original, str):
                user_id = _named_user_id(original, _USER_COLLECTION)
                if user_id is not None:
                    result.add(user_id)
        if len(collections) < 100:
            break
        offset += len(collections)

    directory = Path(graph_dir)
    try:
        directory.stat()
    except FileNotFoundError:
        return result
    for path in directory.iterdir():
        user_id = _named_user_id(path.name, _USER_GRAPH)
        if user_id is not None:
            result.add(user_id)
    return result


def migrate_user_id_autoincrement(
    engine: Engine, *, evidence_user_ids: Iterable[int] = ()
) -> None:
    """Prevent user ID reuse using SQL history and external evidence."""
    if engine.dialect.name == "postgresql":
        _migrate_postgresql_user_sequence(engine, evidence_user_ids)
        return
    if engine.dialect.name != "sqlite":
        raise RuntimeError("user ID evidence migration does not support this database")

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
                _rebuild_users(cursor, engine)

            high_water = max(
                prior_sequence, _max_known_user_id(cursor),
                _max_evidence_user_id(evidence_user_ids),
            )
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


def _migrate_postgresql_user_sequence(
    engine: Engine, evidence_user_ids: Iterable[int]
) -> None:
    high_water = _max_evidence_user_id(evidence_user_ids)
    with engine.begin() as conn:
        if conn.execute(text("SELECT to_regclass('users')")).scalar() is None:
            return
        conn.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        sequence = conn.execute(
            text("SELECT pg_get_serial_sequence('users', 'id')")
        ).scalar()
        if not sequence:
            raise RuntimeError("users.id has no owned PostgreSQL sequence")
        metadata = conn.execute(
            text(
                "SELECT s.seqincrement, s.seqmax, s.seqcycle, s.seqcache, "
                "format('%I.%I', n.nspname, c.relname) "
                "FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid "
                "JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE s.seqrelid=CAST(:sequence AS regclass)"
            ),
            {"sequence": sequence},
        ).first()
        if metadata is None or metadata[0] <= 0 or metadata[2] or metadata[3] != 1:
            raise RuntimeError(
                "users.id sequence must increase without cycling and use CACHE 1"
            )
        _increment, seqmax, _cycle, _cache, qualified_name = metadata
        last_value, is_called = conn.execute(
            text(f"SELECT last_value, is_called FROM {qualified_name}")
        ).one()
        high_water = max(high_water, _max_postgresql_known_user_id(conn))
        if high_water > seqmax:
            raise RuntimeError("user ID evidence exceeds PostgreSQL sequence maximum")
        if high_water > last_value or (high_water == last_value and not is_called):
            conn.execute(
                text("SELECT setval(CAST(:sequence AS regclass), :value, true)"),
                {"sequence": sequence, "value": high_water},
            )


def _max_postgresql_known_user_id(conn) -> int:
    maximum = int(conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM users")).scalar())
    if conn.execute(text("SELECT to_regclass('audit_events')")).scalar():
        rows = conn.execute(text(
            "SELECT user_id, resource_type, resource_id FROM audit_events"
        ))
        for user_id, resource_type, resource_id in rows:
            for value in (user_id, resource_id if resource_type == "user" else None):
                maximum = _max_numeric_id(maximum, value)
    if conn.execute(text("SELECT to_regclass('pending_vector_cleanups')")).scalar():
        for (user_id,) in conn.execute(text("SELECT user_id FROM pending_vector_cleanups")):
            maximum = _max_numeric_id(maximum, user_id)
    return maximum


def _max_numeric_id(maximum: int, value) -> int:
    try:
        return max(maximum, int(value))
    except (TypeError, ValueError):
        return maximum


def _rebuild_users(cursor, engine: Engine) -> None:
    cursor.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='view' ORDER BY rowid"
    )
    views = cursor.fetchall()
    cursor.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND sql IS NOT NULL"
    )
    triggers = cursor.fetchall()
    cursor.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name='users' "
        "AND type='index' AND sql IS NOT NULL"
    )
    indexes = cursor.fetchall()
    for kind, objects in (("TRIGGER", triggers), ("VIEW", views)):
        for name, _sql in objects:
            cursor.execute(f'DROP {kind} "{name.replace(chr(34), chr(34) * 2)}"')
    ddl = str(CreateTable(User.__table__).compile(dialect=engine.dialect))
    ddl = ddl.replace("CREATE TABLE users (", "CREATE TABLE users_new (", 1)
    cursor.execute(ddl)
    existing = {item[1] for item in cursor.execute("PRAGMA table_info(users)")}
    columns = [
        column.name for column in User.__table__.columns if column.name in existing
    ]
    names = ", ".join(f'"{name}"' for name in columns)
    cursor.execute(f"INSERT INTO users_new ({names}) SELECT {names} FROM users")
    cursor.execute("DROP TABLE users")
    cursor.execute("ALTER TABLE users_new RENAME TO users")
    for _name, sql in views:
        cursor.execute(sql)
    for (sql,) in indexes:
        cursor.execute(sql)
    for _name, sql in triggers:
        cursor.execute(sql)


def _max_evidence_user_id(evidence: Iterable[int]) -> int:
    maximum = 0
    for value in evidence:
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or not 0 < value <= _MAX_SQLITE_ID
        ):
            raise ValueError("invalid user ID evidence")
        maximum = max(maximum, value)
    return maximum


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
    if _table_exists(cursor, "pending_vector_cleanups"):
        cursor.execute("SELECT user_id FROM pending_vector_cleanups")
        for (user_id,) in cursor.fetchall():
            maximum = _max_numeric_id(maximum, user_id)
    return maximum


def _table_exists(cursor, name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    )
    return cursor.fetchone() is not None
