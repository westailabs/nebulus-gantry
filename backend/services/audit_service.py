"""Audit trail service.

Records who did what and when (logins, uploads, queries, source views,
exports). Best-effort :meth:`AuditService.record` never raises: an audit
failure is logged but must not break the user's request.

Gated Phase 0 actions use :meth:`AuditService.record_required` (or
``fail_closed=True``): if the audit write fails, the action is refused.

Query text is stored *in the audit table* only when
``GANTRY_AUDIT_STORE_QUERY_TEXT`` is truthy (default off); with it off only
the query length is kept. The flag does NOT control chat history
(``messages``) or long-term memory -- see docs/audit-log-and-citations.md.
Stored query text is redacted (SSN/EIN/email) unless
``GANTRY_AUDIT_REDACT=false``.
"""
import csv
import io
import json
import logging
import os
import re
import threading
from datetime import timezone

from sqlalchemy.orm import Session as DBSession

from backend.models.audit_event import AuditEvent

logger = logging.getLogger(__name__)


class AuditWriteError(RuntimeError):
    """Raised when a fail-closed audit write cannot be persisted."""


CSV_COLUMNS = [
    "id", "timestamp", "user_id", "user_email", "action", "resource_type",
    "resource_id", "doc_ids", "query_text", "detail", "ip_address",
]


_REDACTIONS = [
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN]"),
    (re.compile(r"\b\d{2}-\d{7}\b"), "[EIN]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[EMAIL]"),
]
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

# Count of audit writes that failed in this process; returned by GET /api/admin/audit
# as ``audit_write_failures`` (resets on restart).
write_failures = 0


def redact(text: str) -> str:
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


def _redact_enabled() -> bool:
    return os.getenv("GANTRY_AUDIT_REDACT", "true").lower() in ("true", "1", "yes")


def _safe_cell(value) -> str:
    """Neutralise spreadsheet formula injection (OWASP CSV injection)."""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def _iso_utc(dt) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:  # SQLite drops tzinfo; values are written in UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def store_query_text_enabled() -> bool:
    return os.getenv("GANTRY_AUDIT_STORE_QUERY_TEXT", "false").lower() in ("true", "1", "yes")


class AuditService:
    def __init__(self, db: DBSession):
        self.db = db

    def record(  # noqa: C901
        self,
        action: str,
        user=None,
        *,
        user_email: str | None = None,
        resource_type: str | None = None,
        resource_id: int | None = None,
        doc_ids: list[int] | None = None,
        query_text: str | None = None,
        detail: dict | None = None,
        ip_address: str | None = None,
        fail_closed: bool = False,
    ) -> bool:
        """Persist an audit event.

        Returns True on success. When ``fail_closed`` is False (default),
        failures are counted and logged but never raised. When True, failures
        raise :class:`AuditWriteError` so gated actions can refuse to run.
        """
        global write_failures
        try:
            detail = dict(detail or {})
            stored_query = None
            if query_text is not None:
                if store_query_text_enabled():
                    stored_query = redact(query_text) if _redact_enabled() else query_text
                else:
                    detail["query_chars"] = len(query_text)
        except Exception:
            write_failures += 1
            logger.exception(
                "AUDIT WRITE FAILED for %s (%d failures so far)",
                action, write_failures,
            )
            if fail_closed:
                raise AuditWriteError(f"Audit write failed for {action}") from None
            return False
        # A caller may have left the session failed (e.g. a swallowed flush error).
        # Roll back before touching ORM attributes: reading an expired user on a
        # failed session raises. Then try the write, rolling back and retrying once.
        for attempt in (1, 2):
            try:
                if not self.db.is_active:
                    self.db.rollback()
                self.db.add(AuditEvent(
                    user_id=getattr(user, "id", None),
                    user_email=getattr(user, "email", None) or user_email,
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    doc_ids=json.dumps(doc_ids) if doc_ids is not None else None,
                    query_text=stored_query,
                    detail=json.dumps(detail) if detail else None,
                    ip_address=ip_address,
                ))
                self.db.commit()
                return True
            except Exception:
                try:
                    self.db.rollback()
                except Exception:  # noqa: S110 -- best effort
                    pass
                if attempt == 2:
                    write_failures += 1
                    logger.exception(
                        "AUDIT WRITE FAILED for %s (%d failures so far)",
                        action, write_failures,
                    )
                    if fail_closed:
                        raise AuditWriteError(
                            f"Audit write failed for {action}"
                        ) from None
                    return False
        return False

    def record_required(
        self,
        action: str,
        user=None,
        *,
        user_email: str | None = None,
        resource_type: str | None = None,
        resource_id: int | None = None,
        doc_ids: list[int] | None = None,
        query_text: str | None = None,
        detail: dict | None = None,
        ip_address: str | None = None,
    ) -> None:
        """Fail-closed audit write for gated Phase 0 actions."""
        self.record(
            action,
            user,
            user_email=user_email,
            resource_type=resource_type,
            resource_id=resource_id,
            doc_ids=doc_ids,
            query_text=query_text,
            detail=detail,
            ip_address=ip_address,
            fail_closed=True,
        )

    def list_events(
        self,
        action: str | None = None,
        user_id: int | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[AuditEvent], int]:
        q = self.db.query(AuditEvent)
        if action:
            q = q.filter(AuditEvent.action == action)
        if user_id is not None:
            q = q.filter(AuditEvent.user_id == user_id)
        total = q.count()
        events = q.order_by(AuditEvent.id.desc()).offset(offset).limit(limit).all()
        return events, total


def event_to_dict(e: AuditEvent) -> dict:
    return {
        "id": e.id,
        "timestamp": _iso_utc(e.timestamp),
        "user_id": e.user_id,
        "user_email": e.user_email,
        "action": e.action,
        "resource_type": e.resource_type,
        "resource_id": e.resource_id,
        "doc_ids": json.loads(e.doc_ids) if e.doc_ids else [],
        "query_text": e.query_text,
        "detail": json.loads(e.detail) if e.detail else {},
        "ip_address": e.ip_address,
    }


def events_to_csv(events: list[AuditEvent]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for e in events:
        d = event_to_dict(e)
        w.writerow([_safe_cell(v) for v in (
            d["id"], d["timestamp"], d["user_id"], d["user_email"], d["action"], d["resource_type"],
            d["resource_id"], ";".join(str(i) for i in d["doc_ids"]), d["query_text"],
            json.dumps(d["detail"]) if d["detail"] else "", d["ip_address"],
        )])
    return buf.getvalue()


def client_ip(request) -> str | None:
    try:
        return request.client.host if request and request.client else None
    except Exception:
        return None


APPLY_RESULT_ACTION = "runner.apply_result"
APPLY_MARKER_ACTION = "runner.apply_applied"
OUTCOME_VALUES = frozenset(
    {"applied", "noop", "error", "abandoned", "applied_incomplete"}
)

_in_progress_pending_ids: set[int] = set()
_locked_preview_ids: set[str] = set()
_apply_progress_guard = threading.Lock()


def mark_apply_in_progress(pending_id: int, preview_id: str | None = None) -> None:
    with _apply_progress_guard:
        _in_progress_pending_ids.add(int(pending_id))


def clear_apply_in_progress(pending_id: int, preview_id: str | None = None) -> None:
    with _apply_progress_guard:
        _in_progress_pending_ids.discard(int(pending_id))


def mark_preview_locked(preview_id: str) -> None:
    with _apply_progress_guard:
        _locked_preview_ids.add(str(preview_id))


def clear_preview_locked(preview_id: str) -> None:
    with _apply_progress_guard:
        _locked_preview_ids.discard(str(preview_id))


def apply_is_in_progress(pending_id: int, preview_id: str | None = None) -> bool:
    with _apply_progress_guard:
        if int(pending_id) in _in_progress_pending_ids:
            return True
        if preview_id and str(preview_id) in _locked_preview_ids:
            return True
        return False


def _detail_dict(event: AuditEvent) -> dict:
    try:
        return json.loads(event.detail) if event.detail else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _apply_result_rows(db: DBSession) -> list[AuditEvent]:
    return (
        db.query(AuditEvent)
        .filter(AuditEvent.action == APPLY_RESULT_ACTION)
        .order_by(AuditEvent.id.asc())
        .all()
    )


def _outcome_pending_ids(db: DBSession) -> set[int]:
    ids: set[int] = set()
    for row in _apply_result_rows(db):
        detail = _detail_dict(row)
        if detail.get("outcome") in OUTCOME_VALUES and detail.get("pending_id") is not None:
            try:
                ids.add(int(detail["pending_id"]))
            except (TypeError, ValueError):
                continue
    return ids


def find_pending_apply_result(
    db: DBSession,
    preview_id: str,
) -> AuditEvent | None:
    """Return the open pending apply_result row for ``preview_id``, if any.

    A pending row is open when no later outcome row references its id
    (append-only; Plumb R5-1).
    """
    closed = _outcome_pending_ids(db)
    for row in _apply_result_rows(db):
        detail = _detail_dict(row)
        if (
            detail.get("preview_id") == preview_id
            and detail.get("outcome") == "pending"
            and row.id not in closed
        ):
            return row
    return None


def find_applied_marker(
    db: DBSession,
    *,
    pending_id: int | None = None,
    preview_id: str | None = None,
) -> AuditEvent | None:
    """Return the applied marker for a pending row, matching ``pending_id`` only.

    ``preview_id`` is ignored for matching (R6-4): a later pending row for the
    same preview must not inherit an earlier apply marker.
    """
    if pending_id is None:
        return None
    rows = (
        db.query(AuditEvent)
        .filter(AuditEvent.action == APPLY_MARKER_ACTION)
        .order_by(AuditEvent.id.asc())
        .all()
    )
    for row in rows:
        detail = _detail_dict(row)
        marker_pending = detail.get("pending_id")
        try:
            if marker_pending is not None and int(marker_pending) == int(pending_id):
                return row
        except (TypeError, ValueError):
            continue
    return None


def _durable_apply_completed(detail: dict, pending_id: int) -> bool:
    """True when the worktree marker proves this pending apply (Plumb R7-2)."""
    preview_id = detail.get("preview_id")
    task_id = detail.get("task_id")
    if not preview_id or not task_id:
        return False
    from backend.services.runner.apply_service import preview_apply_proof_valid

    return preview_apply_proof_valid(str(preview_id), str(task_id), int(pending_id))


def ensure_pending_apply_result(
    db: DBSession,
    *,
    user=None,
    resource_type: str | None = None,
    ip_address: str | None = None,
    detail: dict | None = None,
) -> AuditEvent:
    """Append (or reuse an open) pending ``runner.apply_result`` row.

    Fail-closed: raises :class:`AuditWriteError` if the row cannot be persisted.
    Never mutates an existing row.
    """
    detail = dict(detail or {})
    detail.setdefault("outcome", "pending")
    preview_id = detail.get("preview_id")
    if preview_id:
        existing = find_pending_apply_result(db, str(preview_id))
        if existing is not None:
            return existing
    svc = AuditService(db)
    svc.record_required(
        APPLY_RESULT_ACTION,
        user=user,
        resource_type=resource_type,
        ip_address=ip_address,
        detail=detail,
    )
    if not preview_id:
        raise AuditWriteError("pending apply_result requires preview_id")
    row = find_pending_apply_result(db, str(preview_id))
    if row is None:
        raise AuditWriteError("pending apply_result row missing after write")
    return row


def record_applied_marker(
    db: DBSession,
    *,
    pending_id: int,
    preview_id: str,
    task_id: str | None = None,
    user=None,
    resource_type: str | None = None,
    ip_address: str | None = None,
    extra: dict | None = None,
) -> None:
    """Append an applied marker so reconcile never abandons a successful apply."""
    detail = {
        "pending_id": pending_id,
        "preview_id": preview_id,
        "task_id": task_id,
        "outcome": "applied_marker",
    }
    if extra:
        detail.update(extra)
    AuditService(db).record_required(
        APPLY_MARKER_ACTION,
        user=user,
        resource_type=resource_type,
        ip_address=ip_address,
        detail=detail,
    )


def append_apply_outcome(
    db: DBSession,
    pending_event: AuditEvent,
    *,
    detail: dict,
    user=None,
    resource_type: str | None = None,
    ip_address: str | None = None,
    fail_closed: bool = True,
) -> bool:
    """Append an outcome row that references ``pending_event.id`` (never in-place).

    Returns True on success. When ``fail_closed`` is True, raises
    :class:`AuditWriteError` on failure; otherwise returns False.
    """
    pending_detail = _detail_dict(pending_event)
    payload = {
        **detail,
        "pending_id": pending_event.id,
        "preview_id": detail.get("preview_id") or pending_detail.get("preview_id"),
        "task_id": detail.get("task_id") if "task_id" in detail else pending_detail.get("task_id"),
    }
    ok = AuditService(db).record(
        APPLY_RESULT_ACTION,
        user,
        resource_type=resource_type,
        ip_address=ip_address,
        detail=payload,
        fail_closed=fail_closed,
    )
    return bool(ok)


def get_pending_abandon_seconds() -> int:
    """Age cutoff for abandoning orphan pending rows (Lookout R5-3). Default 900s."""
    from backend.config import DEFAULT_PREVIEW_TTL_SECONDS, _get_int_env

    value = _get_int_env("GANTRY_PENDING_ABANDON_SECONDS", DEFAULT_PREVIEW_TTL_SECONDS)
    return value if value >= 1 else DEFAULT_PREVIEW_TTL_SECONDS


def abandon_stale_pending_apply_results(
    db: DBSession,
    *,
    older_than_seconds: int | None = None,
) -> int:
    """Reconcile open pending apply_result rows (Plumb R5-1 / Lookout R5-3).

    Appends an ``abandoned`` outcome only when no outcome row exists for that
    pending id. If an applied marker exists, appends ``applied`` with
    ``audit_incomplete`` instead of abandoning. Never mutates existing rows.
    Returns the number of outcome rows appended.
    """
    from datetime import datetime, timedelta, timezone

    if older_than_seconds is None:
        older_than_seconds = get_pending_abandon_seconds()
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=max(0, older_than_seconds))
    closed = _outcome_pending_ids(db)
    appended = 0
    for row in _apply_result_rows(db):
        detail = _detail_dict(row)
        if detail.get("outcome") != "pending" or row.id in closed:
            continue
        if apply_is_in_progress(row.id, detail.get("preview_id")):
            continue
        ts = row.timestamp
        if ts is not None:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if older_than_seconds > 0 and ts > cutoff:
                continue
        marker = find_applied_marker(db, pending_id=row.id)
        applied = marker is not None or _durable_apply_completed(detail, row.id)
        if applied:
            outcome = {
                "pending_id": row.id,
                "preview_id": detail.get("preview_id"),
                "task_id": detail.get("task_id"),
                "outcome": "applied",
                "audit_incomplete": True,
                "reconciled_at": now.isoformat(),
            }
        else:
            outcome = {
                "pending_id": row.id,
                "preview_id": detail.get("preview_id"),
                "task_id": detail.get("task_id"),
                "outcome": "abandoned",
                "abandoned_at": now.isoformat(),
            }
        try:
            AuditService(db).record_required(
                APPLY_RESULT_ACTION,
                detail=outcome,
            )
            appended += 1
            closed.add(row.id)
        except AuditWriteError:
            logger.exception(
                "Failed to reconcile pending apply_result id=%s", row.id
            )
    return appended
