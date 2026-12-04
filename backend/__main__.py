"""Run Gantry: ``python -m backend``.

Binds to ``BIND_HOST`` (default 127.0.0.1) on ``GANTRY_PORT`` (default 8000). Keep loopback and put a
TLS proxy in front of it; see docs/tls-front.md.
"""
import logging
import os

import uvicorn

from backend.config import settings

logger = logging.getLogger("backend")

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def main() -> None:
    host = settings.bind_host
    port = int(os.getenv("GANTRY_PORT", "8000"))
    if host not in LOOPBACK_HOSTS:
        logger.warning(
            "BIND_HOST is not loopback. Gantry should listen on loopback behind a TLS proxy (docs/tls-front.md)."
        )
    uvicorn.run("backend.main:app", host=host, port=port)


if __name__ == "__main__":
    main()
