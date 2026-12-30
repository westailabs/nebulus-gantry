"""Run Gantry: ``python -m backend``.

Binds to ``BIND_HOST`` (default 127.0.0.1) on ``GANTRY_PORT`` (default 8000). Keep loopback and put a
TLS proxy in front of it; see docs/tls-front.md.

Only this entrypoint (and the docker-compose / Dockerfile commands) read ``BIND_HOST``. A service that
runs ``uvicorn backend.main:app`` directly (for example a LaunchDaemon) must pass ``--host`` itself.
"""
import os

import uvicorn

from backend.config import settings

# Trust X-Forwarded-* only from a proxy on this host. Explicit so a stray FORWARDED_ALLOW_IPS
# environment variable cannot widen trust. Never use "*".
TRUSTED_PROXY_IPS = "127.0.0.1,::1"


def main() -> None:
    uvicorn.run(
        "backend.main:app",
        host=settings.bind_host,
        port=int(os.getenv("GANTRY_PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips=TRUSTED_PROXY_IPS,
    )


if __name__ == "__main__":
    main()
