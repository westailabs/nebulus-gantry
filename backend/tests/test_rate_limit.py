"""Tests for the email-based rate limiter."""

import threading
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.utils.rate_limit import (
    LOCKOUT_SECONDS,
    MAX_ATTEMPTS,
    MAX_ESCALATION,
    WINDOW_SECONDS,
    CLEANUP_INTERVAL,
    _reset_store,
    _store,
    check_rate_limit_for_email,
    record_attempt,
    reset_attempts,
)


@pytest.fixture(autouse=True)
def _clean_store():
    """Reset rate-limit state before and after every test."""
    _reset_store()
    yield
    _reset_store()


# ── Basic allow / block ─────────────────────────────────────────────

def test_allow_under_limit():
    """Requests below MAX_ATTEMPTS should pass without error."""
    email = "user@example.com"
    for _ in range(MAX_ATTEMPTS - 1):
        record_attempt(email)
    # Should not raise
    check_rate_limit_for_email(email)


def test_block_after_max_attempts():
    """Reaching MAX_ATTEMPTS within the window triggers a 429."""
    email = "user@example.com"
    for _ in range(MAX_ATTEMPTS):
        record_attempt(email)
    with pytest.raises(HTTPException) as exc_info:
        check_rate_limit_for_email(email)
    assert exc_info.value.status_code == 429
    assert "Retry-After" in exc_info.value.headers


def test_block_persists_during_lockout():
    """Subsequent checks during lockout keep raising 429."""
    email = "user@example.com"
    for _ in range(MAX_ATTEMPTS):
        record_attempt(email)
    with pytest.raises(HTTPException):
        check_rate_limit_for_email(email)
    # Still locked on next call
    with pytest.raises(HTTPException):
        check_rate_limit_for_email(email)


# ── Email isolation ─────────────────────────────────────────────────

def test_email_isolation():
    """Attempts on one email don't affect another."""
    for _ in range(MAX_ATTEMPTS):
        record_attempt("bad@example.com")
    # Different email should be fine
    check_rate_limit_for_email("good@example.com")


# ── Reset ───────────────────────────────────────────────────────────

def test_reset_clears_attempts():
    """reset_attempts lets the email through again."""
    email = "user@example.com"
    for _ in range(MAX_ATTEMPTS):
        record_attempt(email)
    reset_attempts(email)
    # Should pass now
    check_rate_limit_for_email(email)


# ── Lockout duration & expiry ───────────────────────────────────────

def test_lockout_duration_matches_base():
    """First lockout duration equals LOCKOUT_SECONDS."""
    email = "user@example.com"
    base = 1000.0
    with patch("backend.utils.rate_limit.time.monotonic", return_value=base):
        for _ in range(MAX_ATTEMPTS):
            record_attempt(email)
        with pytest.raises(HTTPException) as exc_info:
            check_rate_limit_for_email(email)
    retry = int(exc_info.value.headers["Retry-After"])
    assert retry == LOCKOUT_SECONDS + 1


def test_lockout_expiry():
    """After the lockout window passes, the email is allowed again."""
    email = "user@example.com"
    t = 1000.0

    with patch("backend.utils.rate_limit.time.monotonic", return_value=t):
        for _ in range(MAX_ATTEMPTS):
            record_attempt(email)
        with pytest.raises(HTTPException):
            check_rate_limit_for_email(email)

    # Jump past lockout
    t_after = t + LOCKOUT_SECONDS + 1
    with patch("backend.utils.rate_limit.time.monotonic", return_value=t_after):
        check_rate_limit_for_email(email)  # should not raise


# ── Escalation with cap ─────────────────────────────────────────────

def test_escalating_lockout():
    """Each successive lockout doubles, up to the cap."""
    email = "user@example.com"
    t = 1000.0

    for cycle in range(MAX_ESCALATION + 2):
        with patch("backend.utils.rate_limit.time.monotonic", return_value=t):
            for _ in range(MAX_ATTEMPTS):
                record_attempt(email)
            with pytest.raises(HTTPException) as exc_info:
                check_rate_limit_for_email(email)

        exp = min(cycle, MAX_ESCALATION)
        expected_duration = LOCKOUT_SECONDS * (2 ** exp)
        retry = int(exc_info.value.headers["Retry-After"])
        assert retry == expected_duration + 1, f"cycle {cycle}: expected {expected_duration + 1}, got {retry}"

        # Advance past lockout for next cycle
        t += expected_duration + 1


# ── Cleanup ─────────────────────────────────────────────────────────

def test_cleanup_removes_expired_entries():
    """Expired entries are purged after CLEANUP_INTERVAL."""
    email = "stale@example.com"
    t = 1000.0

    with patch("backend.utils.rate_limit.time.monotonic", return_value=t):
        record_attempt(email)

    # Advance past window + cleanup interval
    t_cleanup = t + WINDOW_SECONDS + CLEANUP_INTERVAL + 1
    with patch("backend.utils.rate_limit.time.monotonic", return_value=t_cleanup):
        check_rate_limit_for_email("trigger@example.com")  # triggers cleanup

    assert email not in _store


def test_cleanup_preserves_locked_entries():
    """Locked-out entries survive cleanup."""
    email = "locked@example.com"
    t = 1000.0

    with patch("backend.utils.rate_limit.time.monotonic", return_value=t):
        for _ in range(MAX_ATTEMPTS):
            record_attempt(email)
        with pytest.raises(HTTPException):
            check_rate_limit_for_email(email)

    # Cleanup fires but entry is still locked
    t_cleanup = t + CLEANUP_INTERVAL + 1
    with patch("backend.utils.rate_limit.time.monotonic", return_value=t_cleanup):
        check_rate_limit_for_email("other@example.com")

    key = email.lower().strip()
    assert key in _store


# ── Thread safety ───────────────────────────────────────────────────

def test_thread_safety():
    """Concurrent attempts from many threads don't corrupt state."""
    email = "race@example.com"
    num_threads = 20
    barrier = threading.Barrier(num_threads)

    def worker():
        barrier.wait()
        record_attempt(email)

    threads = [threading.Thread(target=worker) for _ in range(num_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    key = email.lower().strip()
    assert len(_store[key].timestamps) == num_threads


# ── Case-insensitive email handling ─────────────────────────────────

def test_case_insensitive_record():
    """Attempts with different casings count together."""
    variants = ["User@Example.COM", "user@example.com", "USER@EXAMPLE.COM"]
    for v in variants[:MAX_ATTEMPTS]:
        record_attempt(v)
    # Pad remaining
    for _ in range(MAX_ATTEMPTS - len(variants[:MAX_ATTEMPTS])):
        record_attempt("user@example.com")

    with pytest.raises(HTTPException):
        check_rate_limit_for_email("USER@example.com")


def test_case_insensitive_reset():
    """Reset with different casing clears the entry."""
    email = "User@Example.COM"
    for _ in range(MAX_ATTEMPTS):
        record_attempt(email)
    reset_attempts("user@example.com")
    check_rate_limit_for_email(email)  # should not raise


# ── Window expiry (timestamps age out) ──────────────────────────────

def test_old_attempts_expire_outside_window():
    """Attempts older than WINDOW_SECONDS don't count."""
    email = "user@example.com"
    t = 1000.0

    with patch("backend.utils.rate_limit.time.monotonic", return_value=t):
        for _ in range(MAX_ATTEMPTS - 1):
            record_attempt(email)

    # Advance past window, add one more attempt
    t_later = t + WINDOW_SECONDS + 1
    with patch("backend.utils.rate_limit.time.monotonic", return_value=t_later):
        record_attempt(email)
        # Only 1 recent attempt — should pass
        check_rate_limit_for_email(email)


# -- Atomic reservation, per-IP bucket and settings-driven limits ----

import time  # noqa: E402

from backend.config import settings  # noqa: E402
from backend.utils.rate_limit import (  # noqa: E402
    ESCALATION_DECAY_SECONDS,
    IP_MAX_ATTEMPTS,
    _ip_store,
    release_ip_slot,
    reserve_login_attempt,
)


class _Clock:
    """Mutable monotonic clock for tests."""

    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_defaults_match_constants():
    """Module constants document the default settings."""
    assert settings.login_max_attempts == MAX_ATTEMPTS
    assert settings.login_window_seconds == WINDOW_SECONDS
    assert settings.login_lockout_seconds == LOCKOUT_SECONDS
    assert settings.login_ip_max_attempts == IP_MAX_ATTEMPTS
    assert settings.login_escalation_decay_seconds == ESCALATION_DECAY_SECONDS


def test_reserve_allows_up_to_limit_then_429():
    for _ in range(MAX_ATTEMPTS):
        reserve_login_attempt("user@example.com", "192.0.2.1")
    with pytest.raises(HTTPException) as exc_info:
        reserve_login_attempt("user@example.com", "192.0.2.1")
    assert exc_info.value.status_code == 429
    assert int(exc_info.value.headers["Retry-After"]) > 0


def test_reserve_is_case_insensitive():
    for i in range(MAX_ATTEMPTS):
        reserve_login_attempt(["A@x.com", "a@X.com"][i % 2], None)
    with pytest.raises(HTTPException):
        reserve_login_attempt(" a@x.com ", None)


def test_reserve_ip_bucket_spans_emails(monkeypatch):
    monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
    for i in range(3):
        reserve_login_attempt(f"u{i}@example.com", "192.0.2.1")
    with pytest.raises(HTTPException):
        reserve_login_attempt("u99@example.com", "192.0.2.1")
    reserve_login_attempt("u99@example.com", "192.0.2.2")  # other IP is fine


def test_reserve_email_limit_does_not_consume_ip_slot():
    for _ in range(MAX_ATTEMPTS):
        reserve_login_attempt("user@example.com", "192.0.2.1")
    with pytest.raises(HTTPException):
        reserve_login_attempt("user@example.com", "192.0.2.1")
    assert len(_ip_store["192.0.2.1"].timestamps) == MAX_ATTEMPTS


def test_reserve_unknown_ip_skips_ip_bucket():
    reserve_login_attempt("user@example.com", None)
    assert not _ip_store


def test_ip_zero_disables_ip_bucket(monkeypatch):
    monkeypatch.setattr(settings, "login_ip_max_attempts", 0)
    for i in range(IP_MAX_ATTEMPTS * 2):
        reserve_login_attempt(f"u{i}@example.com", "192.0.2.1")
    assert not _ip_store


def test_release_ip_slot_gives_back_exactly_one(monkeypatch):
    monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
    for i in range(3):
        reserve_login_attempt(f"u{i}@example.com", "192.0.2.1")
    release_ip_slot("192.0.2.1")
    reserve_login_attempt("again@example.com", "192.0.2.1")  # the freed slot
    with pytest.raises(HTTPException):
        reserve_login_attempt("more@example.com", "192.0.2.1")


def test_release_ip_slot_ignores_unknown():
    release_ip_slot(None)
    release_ip_slot("192.0.2.9")
    assert not _ip_store


def test_reset_attempts_leaves_ip_bucket():
    reserve_login_attempt("user@example.com", "192.0.2.1")
    reset_attempts("user@example.com")
    assert "user@example.com" not in _store
    assert len(_ip_store["192.0.2.1"].timestamps) == 1


def test_reset_store_clears_ip_bucket():
    reserve_login_attempt("user@example.com", "192.0.2.1")
    _reset_store()
    assert not _ip_store and not _store


def test_email_limit_follows_settings(monkeypatch):
    monkeypatch.setattr(settings, "login_max_attempts", 2)
    reserve_login_attempt("cfg@example.com", None)
    reserve_login_attempt("cfg@example.com", None)
    with pytest.raises(HTTPException):
        reserve_login_attempt("cfg@example.com", None)


def test_reserved_attempts_age_out_of_window():
    clock = _Clock()
    with patch("backend.utils.rate_limit.time.monotonic", clock):
        for _ in range(MAX_ATTEMPTS - 1):
            reserve_login_attempt("user@example.com", None)
        clock.now += WINDOW_SECONDS + 1
        for _ in range(MAX_ATTEMPTS):
            reserve_login_attempt("user@example.com", None)  # old ones expired


# -- Concurrency (B1) -------------------------------------------------

def _hammer(n_threads, make_email, ip="192.0.2.1"):
    """Run n_threads concurrent logins with a slow fake authenticate.

    Returns (reached_authenticate, rejected_with_429).
    """
    barrier = threading.Barrier(n_threads)
    guard = threading.Lock()
    counts = {"auth": 0, "429": 0}

    def worker(i):
        barrier.wait()
        try:
            reserve_login_attempt(make_email(i), ip)
        except HTTPException as exc:
            assert exc.status_code == 429
            with guard:
                counts["429"] += 1
            return
        with guard:
            counts["auth"] += 1
        time.sleep(0.05)  # slow bcrypt; the GIL is released here

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return counts["auth"], counts["429"]


def test_concurrent_guesses_same_email_capped():
    reached, rejected = _hammer(40, lambda i: "victim@example.com")
    assert reached == MAX_ATTEMPTS
    assert rejected == 40 - MAX_ATTEMPTS


def test_concurrent_guesses_across_emails_capped_by_ip(monkeypatch):
    monkeypatch.setattr(settings, "login_ip_max_attempts", 3)
    reached, rejected = _hammer(40, lambda i: f"user{i}@example.com")
    assert reached == 3
    assert rejected == 37


# -- Escalation memory (S1) -------------------------------------------

def _lock_out(email, clock, expected_retry_after):
    for _ in range(MAX_ATTEMPTS):
        reserve_login_attempt(email, None)
    with pytest.raises(HTTPException) as exc_info:
        reserve_login_attempt(email, None)
    assert exc_info.value.headers["Retry-After"] == str(expected_retry_after)


def test_escalation_survives_cleanup_between_lockouts():
    clock = _Clock(1000.0)
    with patch("backend.utils.rate_limit.time.monotonic", clock):
        _lock_out("user@example.com", clock, LOCKOUT_SECONDS + 1)
        clock.now += LOCKOUT_SECONDS + 100  # lockout over, cleanup is due
        reserve_login_attempt("someone-else@example.com", None)  # runs cleanup
        rec = _store["user@example.com"]
        assert rec.escalation_count == 1  # kept, not dropped
        _lock_out("user@example.com", clock, LOCKOUT_SECONDS * 2 + 1)


def test_escalation_decays_after_decay_period():
    clock = _Clock(1000.0)
    with patch("backend.utils.rate_limit.time.monotonic", clock):
        _lock_out("user@example.com", clock, LOCKOUT_SECONDS + 1)
        clock.now += LOCKOUT_SECONDS + ESCALATION_DECAY_SECONDS + 10
        reserve_login_attempt("someone-else@example.com", None)  # runs cleanup
        assert "user@example.com" not in _store
        _lock_out("user@example.com", clock, LOCKOUT_SECONDS + 1)  # back to base


def test_escalation_decay_is_configurable(monkeypatch):
    monkeypatch.setattr(settings, "login_escalation_decay_seconds", 60)
    clock = _Clock(1000.0)
    with patch("backend.utils.rate_limit.time.monotonic", clock):
        _lock_out("user@example.com", clock, LOCKOUT_SECONDS + 1)
        clock.now += LOCKOUT_SECONDS + 100
        reserve_login_attempt("someone-else@example.com", None)
        assert "user@example.com" not in _store


# -- Fail-closed flag, escalation cap, lockout signal -----------------

import logging  # noqa: E402

from backend.config import _get_flag_default_on  # noqa: E402
from backend.utils.rate_limit import MAX_ESCALATION as DEFAULT_MAX_ESCALATION  # noqa: E402
from backend.utils.rate_limit import LoginRateLimited  # noqa: E402


@pytest.mark.parametrize("value", ["on", "enabled", "True!", "yes", "1", "true", "TRUE", "", "garbage"])
def test_flag_fails_closed_to_enabled(monkeypatch, value):
    monkeypatch.setenv("LOGIN_RATE_LIMIT_ENABLED", value)
    assert _get_flag_default_on("LOGIN_RATE_LIMIT_ENABLED") is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off", "OFF", " False "])
def test_flag_only_explicit_off_disables(monkeypatch, value):
    monkeypatch.setenv("LOGIN_RATE_LIMIT_ENABLED", value)
    assert _get_flag_default_on("LOGIN_RATE_LIMIT_ENABLED") is False


def test_flag_unset_is_enabled(monkeypatch):
    monkeypatch.delenv("LOGIN_RATE_LIMIT_ENABLED", raising=False)
    assert _get_flag_default_on("LOGIN_RATE_LIMIT_ENABLED") is True


def test_flag_unrecognized_value_warns(monkeypatch, caplog):
    monkeypatch.setenv("LOGIN_RATE_LIMIT_ENABLED", "dissabled")
    with caplog.at_level(logging.WARNING):
        assert _get_flag_default_on("LOGIN_RATE_LIMIT_ENABLED") is True
    assert "LOGIN_RATE_LIMIT_ENABLED" in caplog.text


def test_max_escalation_default_and_cap():
    """Default cap: 15, 30, 60 minutes, then it stays at 60 (not 4 hours)."""
    assert settings.login_max_escalation == DEFAULT_MAX_ESCALATION == 2
    clock = _Clock(1000.0)
    with patch("backend.utils.rate_limit.time.monotonic", clock):
        for expected in (900, 1800, 3600, 3600, 3600):
            _lock_out("user@example.com", clock, expected + 1)
            clock.now += expected + 1


def test_max_escalation_zero_means_flat(monkeypatch):
    monkeypatch.setattr(settings, "login_max_escalation", 0)
    clock = _Clock(1000.0)
    with patch("backend.utils.rate_limit.time.monotonic", clock):
        for _ in range(3):
            _lock_out("user@example.com", clock, LOCKOUT_SECONDS + 1)
            clock.now += LOCKOUT_SECONDS + 1


def test_lockout_exception_marks_only_the_first_request_as_new():
    for _ in range(MAX_ATTEMPTS):
        reserve_login_attempt("user@example.com", "192.0.2.1")
    with pytest.raises(LoginRateLimited) as first:
        reserve_login_attempt("user@example.com", "192.0.2.1")
    with pytest.raises(LoginRateLimited) as again:
        reserve_login_attempt("user@example.com", "192.0.2.1")
    assert first.value.new_lockout is True and first.value.bucket == "email"
    assert again.value.new_lockout is False
    assert first.value.status_code == 429


def test_ip_lockout_exception_reports_ip_bucket(monkeypatch):
    monkeypatch.setattr(settings, "login_ip_max_attempts", 2)
    for i in range(2):
        reserve_login_attempt(f"u{i}@example.com", "192.0.2.1")
    with pytest.raises(LoginRateLimited) as exc_info:
        reserve_login_attempt("u9@example.com", "192.0.2.1")
    assert exc_info.value.bucket == "ip" and exc_info.value.new_lockout is True


def test_concurrent_burst_of_150_cannot_exceed_ip_limit():
    """Lookout's burst: 150 parallel guesses across emails, default IP limit 20."""
    reached, rejected = _hammer(150, lambda i: f"user{i}@example.com")
    assert reached == IP_MAX_ATTEMPTS == 20
    assert rejected == 130
