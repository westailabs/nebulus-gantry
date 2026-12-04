import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

DATA_DIR = Path(os.getenv("GANTRY_DATA_DIR", "data"))


def _get_database_url() -> str:
    return os.getenv("DATABASE_URL", f"sqlite:///./{DATA_DIR}/gantry.db")


def _get_secret_key() -> str:
    """Return the secret key for session signing.

    Priority: SECRET_KEY env var > secret_key_manager (file-backed).
    Delegates to secret_key_manager for generation, persistence, and
    atomic writes with proper file permissions (0o600).

    Note: sessions are random DB-stored tokens, so this key is currently
    reserved for future signing; nothing signs with it yet.
    """
    env_key = (os.getenv("SECRET_KEY") or "").strip()
    if env_key:
        if len(env_key) < 32:
            logger.warning("SECRET_KEY is shorter than 32 characters; use a random 32+ character value.")
        return env_key

    from backend.services.secret_key_manager import get_secret_key

    return get_secret_key(DATA_DIR)


def _get_session_expire_hours() -> int:
    return int(os.getenv("SESSION_EXPIRE_HOURS", "24"))


def _get_flag_default_on(name: str) -> bool:
    """Read a safety-control flag that fails closed.

    Only an explicit false/0/no/off turns it off. Unset, empty, or any other
    value (including typos such as "disabled" or "on!") leaves it enabled, with
    a warning for unrecognized values.
    """
    raw = os.getenv(name)
    if raw is None:
        return True
    value = raw.strip().lower()
    if value in ("false", "0", "no", "off"):
        return False
    if value not in ("", "true", "1", "yes", "on"):
        logger.warning("%s has an unrecognized value; treating it as enabled.", name)
    return True


def _get_int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        logger.warning("%s is not an integer; using default %s.", name, default)
        return default


def _get_overlord_routing_enabled() -> bool:
    return os.getenv("OVERLORD_ROUTING_ENABLED", "true").lower() in ("true", "1", "yes")


def _get_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS")
    if raw:
        return [o.strip() for o in raw.split(",") if o.strip()]
    return ["http://localhost:5173", "http://localhost:3000"]


def _get_bind_host() -> str:
    return os.getenv("BIND_HOST", "127.0.0.1")


def _get_https_enabled() -> bool:
    return os.getenv("HTTPS_ENABLED", "false").lower() in ("true", "1", "yes")


def _get_atom_base_url() -> str:
    return os.getenv("ATOM_BASE_URL", "http://localhost:8010")


def _get_demo_mode() -> bool:
    """CPA demo profile switch (GANTRY_DEMO_MODE). Default off; see docs/cpa-demo-mode.md."""
    return os.getenv("GANTRY_DEMO_MODE", "false").strip().lower() in ("true", "1", "yes")


def _get_demo_firm_name() -> str:
    """Fictional firm name shown in demo mode (GANTRY_DEMO_FIRM_NAME). Empty means none."""
    return (os.getenv("GANTRY_DEMO_FIRM_NAME") or "").strip()


@dataclass
class Settings:
    database_url: str = field(default_factory=_get_database_url)
    secret_key: str = field(default_factory=_get_secret_key, repr=False)
    session_expire_hours: int = field(default_factory=_get_session_expire_hours)
    overlord_routing_enabled: bool = field(default_factory=_get_overlord_routing_enabled)
    cors_origins: list[str] = field(default_factory=_get_cors_origins)
    bind_host: str = field(default_factory=_get_bind_host)
    https_enabled: bool = field(default_factory=_get_https_enabled)
    atom_base_url: str = field(default_factory=_get_atom_base_url)
    demo_mode: bool = field(default_factory=_get_demo_mode)
    demo_firm_name: str = field(default_factory=_get_demo_firm_name)
    # Failed-login rate limiting (see backend/utils/rate_limit.py).
    login_rate_limit_enabled: bool = field(
        default_factory=lambda: _get_flag_default_on("LOGIN_RATE_LIMIT_ENABLED")
    )
    login_max_attempts: int = field(
        default_factory=lambda: max(1, _get_int_env("LOGIN_MAX_ATTEMPTS", 5))
    )
    login_window_seconds: int = field(
        default_factory=lambda: max(1, _get_int_env("LOGIN_WINDOW_SECONDS", 300))
    )
    login_lockout_seconds: int = field(
        default_factory=lambda: max(1, _get_int_env("LOGIN_LOCKOUT_SECONDS", 900))
    )
    # Per client IP; 0 disables the IP bucket (the email bucket still applies).
    login_ip_max_attempts: int = field(
        default_factory=lambda: max(0, _get_int_env("LOGIN_IP_MAX_ATTEMPTS", 20))
    )
    # How long repeat-lockout escalation is remembered after the last lockout ends.
    login_escalation_decay_seconds: int = field(
        default_factory=lambda: max(1, _get_int_env("LOGIN_ESCALATION_DECAY_SECONDS", 86400))
    )
    # Cap on lockout doubling: lockout = base * 2**min(repeat, cap). Default 2: 15, 30, 60 min.
    login_max_escalation: int = field(
        default_factory=lambda: max(0, _get_int_env("LOGIN_MAX_ESCALATION", 2))
    )


def _warn_if_login_limits_off(s: "Settings") -> None:
    if not s.login_rate_limit_enabled:
        logger.warning("LOGIN_RATE_LIMIT_ENABLED is off: failed logins are NOT throttled.")
    elif s.login_ip_max_attempts == 0:
        logger.warning("LOGIN_IP_MAX_ATTEMPTS=0: the per-IP login bucket is disabled.")


settings = Settings()
_warn_if_login_limits_off(settings)
