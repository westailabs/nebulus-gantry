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


def _detail_dict(event: AuditEvent) -> dict:
    try:
        return json.loads(event.detail) if event.detail else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def find_pending_apply_result(
    db: DBSession,
    preview_id: str,
) -> AuditEvent | None:
    """Return the open pending apply_result row for ``preview_id``, if any."""
    rows = (
        db.query(AuditEvent)
        .filter(AuditEvent.action == APPLY_RESULT_ACTION)
        .order_by(AuditEvent.id.asc())
        .all()
    )
    for row in rows:
        detail = _detail_dict(row)
        if detail.get("preview_id") == preview_id and detail.get("outcome") == "pending":
            return row
    return None


def ensure_pending_apply_result(
    db: DBSession,
    *,
    user=None,
    resource_type: str | None = None,
    ip_address: str | None = None,
    detail: dict | None = None,
) -> AuditEvent:
    """Create or reuse a pending ``runner.apply_result`` row (Lookout R4-3).

    Fail-closed: raises :class:`AuditWriteError` if the row cannot be persisted.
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


def finalize_apply_result(
    db: DBSession,
    event: AuditEvent,
    *,
    detail: dict,
    fail_closed: bool = True,
) -> bool:
    """Update a pending apply_result row in place to its final outcome.

    Returns True on success. When ``fail_closed`` is True, raises
    :class:`AuditWriteError` on failure; otherwise returns False.
    """
    global write_failures
    merged = {**_detail_dict(event), **detail}
    try:
        if not db.is_active:
            db.rollback()
        event.detail = json.dumps(merged)
        # Bump timestamp so abandoned/final rows show when they closed.
        from datetime import datetime, timezone

        event.timestamp = datetime.now(timezone.utc)
        db.add(event)
        db.commit()
        return True
    except Exception:
        try:
            db.rollback()
        except Exception:  # noqa: S110 -- best effort
            pass
        write_failures += 1
        logger.exception(
            "AUDIT FINALIZE FAILED for %s (%d failures so far)",
            APPLY_RESULT_ACTION,
            write_failures,
        )
        if fail_closed:
            raise AuditWriteError(
                f"Audit finalize failed for {APPLY_RESULT_ACTION}"
            ) from None
        return False


def abandon_stale_pending_apply_results(
    db: DBSession,
    *,
    older_than_seconds: int = 0,
) -> int:
    """Mark orphan pending apply_result rows as ``abandoned`` (Plumb R4-2).

    A pending row is stale when its outcome is still ``pending``. When
    ``older_than_seconds`` > 0, only rows older than that age are closed.
    Returns the number of rows abandoned.
    """
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=max(0, older_than_seconds))
    rows = (
        db.query(AuditEvent)
        .filter(AuditEvent.action == APPLY_RESULT_ACTION)
        .order_by(AuditEvent.id.asc())
        .all()
    )
    abandoned = 0
    for row in rows:
        detail = _detail_dict(row)
        if detail.get("outcome") != "pending":
            continue
        ts = row.timestamp
        if ts is not None:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if older_than_seconds > 0 and ts > cutoff:
                continue
        detail["outcome"] = "abandoned"
        detail["abandoned_at"] = now.isoformat()
        try:
            row.detail = json.dumps(detail)
            row.timestamp = now
            db.add(row)
            db.commit()
            abandoned += 1
        except Exception:
            try:
                db.rollback()
            except Exception:  # noqa: S110
                pass
            logger.exception("Failed to abandon pending apply_result id=%s", row.id)
    return abandoned
