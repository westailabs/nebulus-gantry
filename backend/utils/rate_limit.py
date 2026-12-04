"""In-memory rate limiter for failed login attempts.

Failures are counted in two independent sliding windows:

* per **email address** (the primary control), and
* per **client IP** (a coarser backstop, with a higher limit because a
  dealership or office LAN behind NAT may share one IP across many users).

After a bucket exceeds its configured number of failed attempts, it is locked
out with escalating durations (capped at ~4 hours). Limits come from
``backend.config.settings`` (``LOGIN_*`` environment variables) and are read
at call time. Only *failed* logins are recorded. A successful login clears the
email bucket but deliberately leaves the IP bucket alone, so an attacker cannot
reset the IP counter by logging in to an account they own between guesses.

Note:
    This rate limiter is per-worker. With multiple uvicorn workers, each
    maintains its own counter. This means the effective limit is
    ``max_attempts * num_workers`` in the worst case. Behind a reverse proxy
    the client IP is the proxy's address (``X-Forwarded-For`` is not trusted),
    so the IP bucket then acts as one shared cap; tune or disable it with
    ``LOGIN_IP_MAX_ATTEMPTS``.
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

CLEANUP_INTERVAL: Final[int] = 600
"""Minimum seconds between automatic expired-entry cleanup sweeps."""


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------

MAX_ESCALATION: Final[int] = 4
"""Maximum escalation exponent (caps lockout at base * 2^4 = ~4 hours)."""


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

def record_attempt(email: str) -> None:
    """Record a failed login attempt for *email*.

    Args:
        email: The email address used in the login attempt.
    """
    key = email.lower().strip()
    now = time.monotonic()
    with _lock:
        rec = _store.setdefault(key, _AttemptRecord())
        rec.timestamps.append(now)


def record_ip_attempt(ip: Optional[str]) -> None:
    """Record a failed login attempt from client address *ip*.

    Args:
        ip: The client address, or ``None`` when unknown (ignored).
    """
    if not ip:
        return
    now = time.monotonic()
    with _lock:
        rec = _ip_store.setdefault(ip, _AttemptRecord())
        rec.timestamps.append(now)


def reset_attempts(email: str) -> None:
    """Clear all attempt history for *email* (e.g. after successful login).

    The per-IP bucket is intentionally not cleared; see the module docstring.

    Args:
        email: The email address to reset.
    """
    key = email.lower().strip()
    with _lock:
        _store.pop(key, None)


# ---------------------------------------------------------------------------
# FastAPI dependency
# ---------------------------------------------------------------------------

def check_rate_limit_for_email(email: str) -> None:
    """Check if the given email is rate-limited. Raise 429 if so.

    Call this at the start of the login handler, before authentication.

    Usage::

        @router.post("/login")
        def login(credentials: LoginRequest, ...):
            check_rate_limit_for_email(credentials.email)
            ...

    Args:
        email: The email address from the login attempt.

    Raises:
        HTTPException: 429 Too Many Requests with a ``Retry-After`` header
            when the email has exceeded ``settings.login_max_attempts``
            within ``settings.login_window_seconds``.
    """
    _check(_store, email.lower().strip(), settings.login_max_attempts)


def check_rate_limit_for_ip(ip: Optional[str]) -> None:
    """Check if the given client IP is rate-limited. Raise 429 if so.

    A no-op when *ip* is unknown or ``settings.login_ip_max_attempts`` is 0.

    Args:
        ip: The client address of the login request.

    Raises:
        HTTPException: 429 Too Many Requests with a ``Retry-After`` header.
    """
    if not ip or settings.login_ip_max_attempts <= 0:
        return
    _check(_ip_store, ip, settings.login_ip_max_attempts)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _check(store: dict[str, _AttemptRecord], key: str, max_attempts: int) -> None:
    """Raise 429 if *key* in *store* is locked out or over *max_attempts*."""
    now = time.monotonic()
    window = settings.login_window_seconds

    with _lock:
        _maybe_cleanup(now)
        rec = store.get(key)
        if rec is None:
            return

        # Currently locked out?
        if now < rec.lockout_until:
            retry_after = int(rec.lockout_until - now) + 1
            raise HTTPException(
                status_code=429,
                detail="Too many login attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )

        # Prune timestamps outside the window
        cutoff = now - window
        rec.timestamps = [t for t in rec.timestamps if t > cutoff]

        # Check if limit exceeded
        if len(rec.timestamps) >= max_attempts:
            # Escalating lockout: base * 2^escalation_count (capped)
            exp = min(rec.escalation_count, MAX_ESCALATION)
            duration = settings.login_lockout_seconds * (2 ** exp)
            rec.lockout_until = now + duration
            rec.escalation_count += 1
            rec.timestamps.clear()
            retry_after = int(duration) + 1
            raise HTTPException(
                status_code=429,
                detail="Too many login attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )


def _maybe_cleanup(now: float) -> None:
    """Remove expired entries periodically to prevent memory leaks.

    Must be called while holding ``_lock``.

    Args:
        now: Current monotonic timestamp.
    """
    global _last_cleanup
    if now - _last_cleanup < CLEANUP_INTERVAL:
        return
    _last_cleanup = now

    cutoff = now - settings.login_window_seconds
    for store in (_store, _ip_store):
        to_delete: list[str] = []
        for key, rec in store.items():
            # Safe to remove if not locked out and no recent timestamps
            if rec.lockout_until <= now:
                rec.timestamps = [t for t in rec.timestamps if t > cutoff]
                if not rec.timestamps:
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
