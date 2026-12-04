"""In-memory rate limiter for failed login attempts.

Failures are counted in two independent sliding windows:

* per **email address** (the primary control), and
* per **client IP** (a coarser backstop, with a higher limit because a
  dealership or office LAN behind NAT may share one IP across many users).

After a bucket exceeds its configured number of failed attempts, it is locked
out with escalating durations (doubling each time, capped by
``settings.login_max_escalation``; the default of 2 gives 15, 30 and 60 min). Escalation is remembered
for ``settings.login_escalation_decay_seconds`` (default 24 h) after the last
lockout ends, so repeat offenders keep escalating even across cleanup sweeps.
Limits come from ``backend.config.settings`` (``LOGIN_*`` environment
variables) and are read at call time.

Concurrency:
    ``login()`` runs in a threadpool and bcrypt releases the GIL, so a
    check-then-record sequence would let many parallel guesses through before
    any failure is recorded. The login route therefore calls
    :func:`reserve_login_attempt`, which prunes, checks and records the attempt
    (email and IP buckets) in **one critical section** *before* the password is
    verified. At most ``max_attempts`` attempts per bucket can reach
    ``authenticate`` per window. A successful login calls
    :func:`reset_attempts` (clears the email bucket) and
    :func:`release_ip_slot` (gives back that one IP slot, but does not clear
    the IP bucket, so an attacker cannot reset it by logging in to an account
    they own between guesses).

Client IP:
    The IP is ``request.client.host`` as uvicorn resolves it. uvicorn runs with
    proxy headers on and trusts ``X-Forwarded-For`` only from the addresses in
    ``--forwarded-allow-ips``, which this repo's run config sets explicitly to
    ``127.0.0.1`` (``backend/Dockerfile`` and ``docker-compose.yml``). So a
    request from 127.0.0.1 carrying ``X-Forwarded-For: 198.51.100.7`` is
    bucketed under 198.51.100.7, while the same header from any other address
    is ignored. uvicorn takes the right-most address that is not itself
    trusted, so a client-supplied prefix does not choose the bucket. See
    ``docs/login-rate-limiting.md`` for the proxy requirements.

Note:
    This rate limiter is per-worker. With multiple uvicorn workers, each
    maintains its own counter. This means the effective limit is
    ``max_attempts * num_workers`` in the worst case.
"""

import threading
import time
from dataclasses import dataclass, field
from typing import Final, Optional

from fastapi import HTTPException

from backend.config import settings

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

MAX_ATTEMPTS: Final[int] = 5
"""Default failed attempts per email before lockout (``LOGIN_MAX_ATTEMPTS``)."""

WINDOW_SECONDS: Final[int] = 300
"""Default sliding window in seconds (``LOGIN_WINDOW_SECONDS``)."""

LOCKOUT_SECONDS: Final[int] = 900
"""Default base lockout in seconds (``LOGIN_LOCKOUT_SECONDS``)."""

IP_MAX_ATTEMPTS: Final[int] = 20
"""Default failed attempts per client IP before lockout (``LOGIN_IP_MAX_ATTEMPTS``)."""

ESCALATION_DECAY_SECONDS: Final[int] = 86400
"""Default escalation memory in seconds (``LOGIN_ESCALATION_DECAY_SECONDS``)."""

CLEANUP_INTERVAL: Final[int] = 600
"""Minimum seconds between automatic expired-entry cleanup sweeps."""


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------

MAX_ESCALATION: Final[int] = 2
"""Default cap on the doubling exponent (``LOGIN_MAX_ESCALATION``).

Lockout = base * 2**min(repeat, cap), so 15, 30 and 60 minutes at the default.
"""


class LoginRateLimited(HTTPException):
    """429 raised when a login bucket is locked out.

    Attributes:
        bucket: ``"email"`` or ``"ip"``.
        new_lockout: True only for the request that started the lockout, so the
            caller can audit it once instead of once per blocked request.
        retry_after: Seconds until retry (the ``Retry-After`` value).
    """

    def __init__(self, retry_after: int, bucket: str, new_lockout: bool):
        super().__init__(
            status_code=429,
            detail="Too many login attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
        self.retry_after = retry_after
        self.bucket = bucket
        self.new_lockout = new_lockout


@dataclass
class _AttemptRecord:
    """Tracks failed attempts and lockout state for a single key."""

    timestamps: list[float] = field(default_factory=list)
    lockout_until: float = 0.0
    escalation_count: int = 0


_store: dict[str, _AttemptRecord] = {}
_ip_store: dict[str, _AttemptRecord] = {}
_lock: threading.Lock = threading.Lock()
_last_cleanup: float = 0.0


# ---------------------------------------------------------------------------
# Public helpers (for use in login route)
# ---------------------------------------------------------------------------

def reserve_login_attempt(email: str, ip: Optional[str]) -> None:
    """Atomically check and reserve one login attempt. Raise 429 if limited.

    Under a single lock: prune, check the IP bucket (unless disabled or the IP
    is unknown) and the email bucket, then record this attempt in both. Call it
    *before* verifying the password. On success call :func:`reset_attempts` and
    :func:`release_ip_slot`; on failure do nothing (the slot stays used).

    Args:
        email: The email address from the login attempt.
        ip: The client address, or ``None`` when unknown (IP bucket skipped).

    Raises:
        HTTPException: 429 Too Many Requests with a ``Retry-After`` header.
    """
    key = email.lower().strip()
    use_ip = bool(ip) and settings.login_ip_max_attempts > 0
    now = time.monotonic()
    with _lock:
        _maybe_cleanup(now)
        if use_ip:
            _evaluate(_ip_store, ip, settings.login_ip_max_attempts, now)
        _evaluate(_store, key, settings.login_max_attempts, now)
        # Both buckets passed: record the attempt in both.
        _store.setdefault(key, _AttemptRecord()).timestamps.append(now)
        if use_ip:
            _ip_store.setdefault(ip, _AttemptRecord()).timestamps.append(now)


def release_ip_slot(ip: Optional[str]) -> None:
    """Give back one IP slot reserved by a login that then succeeded.

    Does not clear the IP bucket; only the slot this attempt used.

    Args:
        ip: The client address, or ``None`` (ignored).
    """
    if not ip:
        return
    with _lock:
        rec = _ip_store.get(ip)
        if rec is not None and rec.timestamps:
            rec.timestamps.pop()


def reset_attempts(email: str) -> None:
    """Clear all attempt history for *email* (e.g. after successful login).

    The per-IP bucket is intentionally not cleared; see the module docstring.

    Args:
        email: The email address to reset.
    """
    key = email.lower().strip()
    with _lock:
        _store.pop(key, None)


def record_attempt(email: str) -> None:
    """Record a failed login attempt for *email* (non-atomic building block).

    The login route uses :func:`reserve_login_attempt` instead.

    Args:
        email: The email address used in the login attempt.
    """
    key = email.lower().strip()
    now = time.monotonic()
    with _lock:
        rec = _store.setdefault(key, _AttemptRecord())
        rec.timestamps.append(now)


def check_rate_limit_for_email(email: str) -> None:
    """Check if the given email is rate-limited. Raise 429 if so.

    Check only; it records nothing, so concurrent callers can all pass. The
    login route uses :func:`reserve_login_attempt` instead.

    Args:
        email: The email address from the login attempt.

    Raises:
        HTTPException: 429 Too Many Requests with a ``Retry-After`` header
            when the email has exceeded ``settings.login_max_attempts``
            within ``settings.login_window_seconds``.
    """
    now = time.monotonic()
    with _lock:
        _maybe_cleanup(now)
        _evaluate(_store, email.lower().strip(), settings.login_max_attempts, now)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _evaluate(
    store: dict[str, _AttemptRecord], key: str, max_attempts: int, now: float
) -> None:
    """Raise 429 (:class:`LoginRateLimited`) if *key* is locked out or at *max_attempts*.

    Must be called while holding ``_lock``. May start a lockout.
    """
    rec = store.get(key)
    if rec is None:
        return
    bucket = "ip" if store is _ip_store else "email"

    # Currently locked out?
    if now < rec.lockout_until:
        raise LoginRateLimited(
            int(rec.lockout_until - now) + 1, bucket, new_lockout=False
        )

    # Escalation is forgotten once the decay period after the last lockout passes
    if (
        rec.escalation_count
        and now >= rec.lockout_until + settings.login_escalation_decay_seconds
    ):
        rec.escalation_count = 0

    # Prune timestamps outside the window
    cutoff = now - settings.login_window_seconds
    rec.timestamps = [t for t in rec.timestamps if t > cutoff]

    # Check if limit exceeded
    if len(rec.timestamps) >= max_attempts:
        # Escalating lockout: base * 2^repeat, with the exponent capped
        exp = min(rec.escalation_count, settings.login_max_escalation)
        duration = settings.login_lockout_seconds * (2 ** exp)
        rec.lockout_until = now + duration
        rec.escalation_count += 1
        rec.timestamps.clear()
        raise LoginRateLimited(int(duration) + 1, bucket, new_lockout=True)


def _maybe_cleanup(now: float) -> None:
    """Remove expired entries periodically to prevent memory leaks.

    A record is dropped only when it is not locked out, has no recent
    attempts, and either never escalated or its escalation has decayed
    (``login_escalation_decay_seconds`` after the lockout ended). Keeping
    escalated records is what makes repeat lockouts keep growing.

    Must be called while holding ``_lock``.

    Args:
        now: Current monotonic timestamp.
    """
    global _last_cleanup
    if now - _last_cleanup < CLEANUP_INTERVAL:
        return
    _last_cleanup = now

    cutoff = now - settings.login_window_seconds
    decay = settings.login_escalation_decay_seconds
    for store in (_store, _ip_store):
        to_delete: list[str] = []
        for key, rec in store.items():
            if rec.lockout_until > now:
                continue
            rec.timestamps = [t for t in rec.timestamps if t > cutoff]
            if rec.timestamps:
                continue
            if rec.escalation_count and now < rec.lockout_until + decay:
                continue
            to_delete.append(key)
        for key in to_delete:
            del store[key]


# ---------------------------------------------------------------------------
# Testing helpers
# ---------------------------------------------------------------------------

def _reset_store() -> None:
    """Clear all rate-limit state. For testing only."""
    global _last_cleanup
    with _lock:
        _store.clear()
        _ip_store.clear()
        _last_cleanup = 0.0
