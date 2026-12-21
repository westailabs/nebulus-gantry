import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

DATA_DIR = Path(os.getenv("GANTRY_DATA_DIR", "data"))

# Safe default lifetime of a frozen preview; override with GANTRY_PREVIEW_TTL_SECONDS.
DEFAULT_PREVIEW_TTL_SECONDS = 900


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
    """Interface the server binds to. Loopback by default; put a TLS proxy in front (docs/tls-front.md)."""
    return os.getenv("BIND_HOST", "127.0.0.1")


def _get_https_enabled() -> bool:
    """True when users reach Gantry over https (TLS proxy). Makes the session cookie Secure."""
    return os.getenv("HTTPS_ENABLED", "false").lower() in ("true", "1", "yes")


def _csv_env(name: str) -> list[str]:
    return [v.strip() for v in (os.getenv(name) or "").split(",") if v.strip()]


def _get_docker_host() -> str:
    """Explicit Docker connection URL from GANTRY_DOCKER_HOST only.

    Empty means "not configured": Docker management stays disabled and logs an
    error. Gantry does not read DOCKER_HOST or the Docker CLI context.
    """
    return (os.getenv("GANTRY_DOCKER_HOST") or "").strip()


def _get_docker_allowed_containers() -> list[str]:
    """Exact container names the admin routes may list, restart, or read logs from."""
    return _csv_env("GANTRY_DOCKER_ALLOWED_CONTAINERS")


def _get_docker_allowed_projects() -> list[str]:
    """Compose project names whose containers are treated as Gantry's own.

    Default is empty: exact names in GANTRY_DOCKER_ALLOWED_CONTAINERS are the
    default allowlist. Set this only to opt into label-based matching.
    """
    return _csv_env("GANTRY_DOCKER_ALLOWED_PROJECTS")


DOCKER_LOG_MAX_LINES_CEILING = 100_000
DOCKER_LOG_MAX_SECONDS_CEILING = 3600.0
DOCKER_LOG_MAX_BYTES_CEILING = 50_000_000
DOCKER_LOG_MAX_BYTES_DEFAULT = 1_000_000


def _get_docker_log_max_lines() -> int:
    """Max lines per admin log stream (GANTRY_DOCKER_LOG_MAX_LINES)."""
    raw = os.getenv("GANTRY_DOCKER_LOG_MAX_LINES")
    if raw is None or not str(raw).strip():
        return 1000
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(
            "GANTRY_DOCKER_LOG_MAX_LINES must be an integer"
        ) from exc
    return min(max(1, value), DOCKER_LOG_MAX_LINES_CEILING)


def _get_docker_log_max_bytes() -> int:
    """Max bytes per admin log stream (GANTRY_DOCKER_LOG_MAX_BYTES)."""
    raw = os.getenv("GANTRY_DOCKER_LOG_MAX_BYTES")
    if raw is None or not str(raw).strip():
        return DOCKER_LOG_MAX_BYTES_DEFAULT
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(
            "GANTRY_DOCKER_LOG_MAX_BYTES must be an integer"
        ) from exc
    return min(max(1, value), DOCKER_LOG_MAX_BYTES_CEILING)


def _get_docker_log_max_seconds() -> float:
    """Max seconds per admin log stream (GANTRY_DOCKER_LOG_MAX_SECONDS)."""
    raw = os.getenv("GANTRY_DOCKER_LOG_MAX_SECONDS")
    if raw is None or not str(raw).strip():
        return 60.0
    try:
        value = float(str(raw).strip())
    except ValueError as exc:
        raise ValueError(
            "GANTRY_DOCKER_LOG_MAX_SECONDS must be a number"
        ) from exc
    if not math.isfinite(value):
        raise ValueError(
            "GANTRY_DOCKER_LOG_MAX_SECONDS must be a finite number"
        )
    return min(max(1.0, value), DOCKER_LOG_MAX_SECONDS_CEILING)


def _get_atom_base_url() -> str:
    return os.getenv("ATOM_BASE_URL", "http://localhost:8010")


def _get_demo_mode() -> bool:
    """CPA demo profile switch (GANTRY_DEMO_MODE). Default off; see docs/cpa-demo-mode.md."""
    return os.getenv("GANTRY_DEMO_MODE", "false").strip().lower() in ("true", "1", "yes")


def _get_demo_firm_name() -> str:
    """Fictional firm name shown in demo mode (GANTRY_DEMO_FIRM_NAME). Empty means none."""
    return (os.getenv("GANTRY_DEMO_FIRM_NAME") or "").strip()


def _get_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("true", "1", "yes", "on")


def _get_runner_adapter() -> str:
    """Runner adapter (GANTRY_RUNNER_ADAPTER): ``mock`` (default, offline) or ``grok``.

    Mock stays the local-testing default; ``get_adapter()`` refuses it when
    ``GANTRY_ENV=production``.
    """
    return (os.getenv("GANTRY_RUNNER_ADAPTER") or "mock").strip().lower()


def _get_gantry_env() -> str:
    """Deployment label (GANTRY_ENV). Empty for local; ``production`` refuses mock."""
    return (os.getenv("GANTRY_ENV") or "").strip().lower()


def _get_worktree_root() -> str:
    """Writable root for per-task worktrees (GANTRY_WORKTREE_ROOT).

    Defaults to ``/var/lib/gantry/worktrees`` inside a container and
    ``<data dir>/worktrees`` otherwise. Only gantry-apply mounts this RW.
    """
    explicit = (os.getenv("GANTRY_WORKTREE_ROOT") or "").strip()
    if explicit:
        return explicit
    if Path("/.dockerenv").exists():
        return "/var/lib/gantry/worktrees"
    return str(DATA_DIR / "worktrees")


def _get_url_env(name: str) -> str:
    return (os.getenv(name) or "").strip().rstrip("/")


def _get_projects_allowed() -> list[str]:
    """Project names the runner may touch (GANTRY_PROJECTS_ALLOWED). Empty/false means none."""
    values = _csv_env("GANTRY_PROJECTS_ALLOWED")
    return [v for v in values if v.lower() not in ("false", "0", "no", "off", "none")]


def _get_preview_ttl_seconds() -> int:
    """Preview lifetime (GANTRY_PREVIEW_TTL_SECONDS). Default 900s; invalid or <1 falls back to default."""
    value = _get_int_env("GANTRY_PREVIEW_TTL_SECONDS", DEFAULT_PREVIEW_TTL_SECONDS)
    return value if value >= 1 else DEFAULT_PREVIEW_TTL_SECONDS


def _get_mcp_read_roots() -> list[str]:
    """Absolute roots MCP read tools may realpath into (GANTRY_MCP_READ_ROOTS)."""
    return _csv_env("GANTRY_MCP_READ_ROOTS") or (["/workspaces"] if Path("/.dockerenv").exists() else [])


def _token_env(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


@dataclass
class Settings:
    database_url: str = field(default_factory=_get_database_url)
    secret_key: str = field(default_factory=_get_secret_key, repr=False)
    session_expire_hours: int = field(default_factory=_get_session_expire_hours)
    overlord_routing_enabled: bool = field(default_factory=_get_overlord_routing_enabled)
    cors_origins: list[str] = field(default_factory=_get_cors_origins)
    bind_host: str = field(default_factory=_get_bind_host)
    https_enabled: bool = field(default_factory=_get_https_enabled)
    docker_host: str = field(default_factory=_get_docker_host)
    docker_allowed_containers: list[str] = field(default_factory=_get_docker_allowed_containers)
    docker_allowed_projects: list[str] = field(default_factory=_get_docker_allowed_projects)
    docker_log_max_lines: int = field(default_factory=_get_docker_log_max_lines)
    docker_log_max_seconds: float = field(default_factory=_get_docker_log_max_seconds)
    docker_log_max_bytes: int = field(default_factory=_get_docker_log_max_bytes)
    atom_base_url: str = field(default_factory=_get_atom_base_url)
    demo_mode: bool = field(default_factory=_get_demo_mode)
    demo_firm_name: str = field(default_factory=_get_demo_firm_name)
    # Phase 1A runner (plan -> frozen preview -> approve/deny -> apply once).
    runner_adapter: str = field(default_factory=_get_runner_adapter)
    gantry_env: str = field(default_factory=_get_gantry_env)
    worktree_root: str = field(default_factory=_get_worktree_root)
    grok_binary: str = field(default_factory=lambda: (os.getenv("GANTRY_GROK_BINARY") or "grok").strip() or "grok")
    # Empty URL means in-process; set to proxy plan/apply to the runner/apply services.
    runner_url: str = field(default_factory=lambda: _get_url_env("GANTRY_RUNNER_URL"))
    apply_url: str = field(default_factory=lambda: _get_url_env("GANTRY_APPLY_URL"))
    # Separate secrets for runner vs apply (legacy GANTRY_INTERNAL_TOKEN accepted as fallback).
    runner_token: str = field(
        default_factory=lambda: _token_env("GANTRY_RUNNER_TOKEN", "GANTRY_INTERNAL_TOKEN"),
        repr=False,
    )
    apply_token: str = field(
        default_factory=lambda: _token_env("GANTRY_APPLY_TOKEN", "GANTRY_INTERNAL_TOKEN"),
        repr=False,
    )
    # Deprecated alias kept for older call sites; prefer runner_token / apply_token.
    internal_token: str = field(
        default_factory=lambda: _token_env(
            "GANTRY_INTERNAL_TOKEN", "GANTRY_RUNNER_TOKEN", "GANTRY_APPLY_TOKEN"
        ),
        repr=False,
    )
    runner_tasks_file: str = field(default_factory=lambda: (os.getenv("GANTRY_RUNNER_TASKS_FILE") or "").strip())
    preview_ttl_seconds: int = field(default_factory=_get_preview_ttl_seconds)
    mcp_read_roots: list[str] = field(default_factory=_get_mcp_read_roots)
    connectors_enabled: bool = field(default_factory=lambda: _get_bool_env("GANTRY_CONNECTORS_ENABLED"))
    projects_allowed: list[str] = field(default_factory=_get_projects_allowed)
    openrouter_enabled: bool = field(default_factory=lambda: _get_bool_env("GANTRY_OPENROUTER_ENABLED"))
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

# The CORS middleware is configured with credentials (the session cookie is cookie-only auth).
CORS_ALLOW_CREDENTIALS = True


class InsecureConfigError(RuntimeError):
    """Raised at startup when the configuration would weaken the security posture."""


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _origin_host(origin: str) -> str:
    return (urlparse(origin).hostname or "").lower()


def validate_cors_config(
    origins: list[str],
    allow_credentials: bool = CORS_ALLOW_CREDENTIALS,
    https_enabled: bool = False,
) -> None:
    """Refuse to start on a CORS/transport combination that weakens the cookie-only auth.

    With credentials on, refuse:

    - ``*``: Starlette answers it by reflecting the caller's Origin with
      ``Access-Control-Allow-Credentials: true``, so any origin could make credentialed requests.
    - ``null``: sandboxed iframes and ``file://`` pages send it.
    - a non-loopback ``https://`` origin while ``HTTPS_ENABLED`` is false: the proxy and CORS say https
      but the session cookie would not be marked Secure. Set ``HTTPS_ENABLED=true``.
    - a non-loopback ``http://`` origin while ``HTTPS_ENABLED`` is true: plaintext origin next to a
      Secure-only cookie. Use the https origin.
    """
    if not allow_credentials:
        return
    cleaned = [origin.strip() for origin in origins]
    if any(origin == "*" for origin in cleaned):
        raise InsecureConfigError(
            "CORS_ORIGINS contains '*' while allow_credentials is enabled. "
            "Set CORS_ORIGINS to the exact https origin(s) users browse to, e.g. https://gantry.example.com."
        )
    if any(origin.lower() == "null" for origin in cleaned):
        raise InsecureConfigError(
            "CORS_ORIGINS contains 'null' while allow_credentials is enabled. Remove it; list real origins only."
        )
    remote = [o for o in cleaned if _origin_host(o) not in LOOPBACK_HOSTS]
    if not https_enabled and any(o.lower().startswith("https://") for o in remote):
        raise InsecureConfigError(
            "CORS_ORIGINS has an https:// origin but HTTPS_ENABLED is not true, so the session cookie "
            "would not be Secure. Set HTTPS_ENABLED=true."
        )
    if https_enabled and any(o.lower().startswith("http://") for o in remote):
        raise InsecureConfigError(
            "HTTPS_ENABLED is true but CORS_ORIGINS has a non-loopback http:// origin. "
            "Use the https:// origin only."
        )


def log_transport_warnings(current: "Settings") -> None:
    """Warn (never fail) when the bind is not loopback, or is not loopback and not https."""
    if current.bind_host not in LOOPBACK_HOSTS:
        logger.warning(
            "BIND_HOST is not loopback. Gantry should listen on loopback behind a TLS proxy (docs/tls-front.md)."
        )
        if not current.https_enabled:
            logger.warning(
                "Gantry is bound beyond loopback and HTTPS_ENABLED is false: the session cookie travels "
                "in plaintext. Put a TLS proxy in front and set HTTPS_ENABLED=true."
            )
