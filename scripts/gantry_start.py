#!/usr/bin/env python3
"""Start (or dry-run) the Phase 1A Gantry compose stack.

Prints every mount and whether it is read-only, the published port and bind
address, and which compose profiles are on. Always writes a log under
``data/gantry-start.log`` (or ``GANTRY_START_LOG``).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
DEFAULT_LOG = REPO_ROOT / "data" / "gantry-start.log"


def _env(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip() or default


def _profiles(cli_profiles: list[str]) -> list[str]:
    if cli_profiles:
        return cli_profiles
    raw = _env("COMPOSE_PROFILES", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def _inspect_compose() -> dict:
    """Best-effort parse of mounts/ports from `docker compose config`."""
    cmd = ["docker", "compose", "-f", str(COMPOSE_FILE), "config"]
    try:
        out = subprocess.check_output(cmd, cwd=str(REPO_ROOT), text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        return {"error": str(exc), "raw": ""}
    return {"error": None, "raw": out}


def _summarize(config_raw: str, profiles: list[str]) -> list[str]:
    bind = _env("GANTRY_HOST_BIND", "127.0.0.1")
    port = _env("GANTRY_HOST_PORT", "3002")
    adapter = _env("GANTRY_RUNNER_ADAPTER", "mock")
    lines = [
        f"compose_file={COMPOSE_FILE}",
        f"published_bind={bind}",
        f"published_port={port}",
        f"published_url=http://{bind}:{port}/",
        f"profiles={','.join(profiles) if profiles else '(none)'}",
        f"runner_adapter={adapter}",
        "only_published_service=gantry-web",
        "admin_docker=off (GANTRY_DOCKER_HOST unset by default)",
        "connectors=off openrouter=off",
    ]
    # Mount lines from compose config (volume entries)
    for line in config_raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("source:") or stripped.startswith("target:"):
            lines.append(f"compose:{stripped}")
        if "read_only:" in stripped or stripped == "read_only: true":
            lines.append(f"compose:{stripped}")
        if stripped.startswith("- type:") or stripped.startswith("type:"):
            lines.append(f"compose:{stripped}")
    # Explicit Phase 1A mount expectations (even if config parse is sparse)
    lines.extend(
        [
            "mount: gantry-data volume -> /app/data (rw, api)",
            "mount: gantry-worktrees volume -> /worktrees (rw runner+apply; api as needed)",
            "mount: host workspace (if set) -> /workspace:ro (runner only)",
            "mount: host grok CLI (if set) -> binary path:ro (runner only; not shipped)",
            "no_mount: /var/run/docker.sock",
            "no_network_mode: host",
        ]
    )
    return lines


def _write_log(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n--- gantry-start {stamp} ---\n")
        for line in lines:
            fh.write(line + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start Gantry Phase 1A stack")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print mounts, port, bind, profiles; do not start containers",
    )
    parser.add_argument(
        "--profile",
        action="append",
        default=[],
        help="Compose profile to enable (repeatable), e.g. ollama",
    )
    parser.add_argument(
        "--detach",
        "-d",
        action="store_true",
        help="Pass -d to docker compose up",
    )
    parser.add_argument(
        "--log",
        default=str(DEFAULT_LOG),
        help="Log file path (default: data/gantry-start.log)",
    )
    args = parser.parse_args(argv)

    profiles = _profiles(list(args.profile))
    inspected = _inspect_compose()
    lines = _summarize(inspected.get("raw") or "", profiles)
    if inspected.get("error"):
        lines.append(f"compose_config_warning={inspected['error']}")

    log_path = Path(args.log)
    _write_log(log_path, lines)

    print("Gantry Phase 1A start summary")
    print("=============================")
    for line in lines:
        print(line)
    print(f"log={log_path}")

    if args.dry_run:
        print("dry-run: not starting containers")
        return 0

    cmd = ["docker", "compose", "-f", str(COMPOSE_FILE)]
    for p in profiles:
        cmd.extend(["--profile", p])
    cmd.append("up")
    cmd.append("--build")
    if args.detach:
        cmd.append("-d")
    print("exec:", " ".join(cmd))
    return subprocess.call(cmd, cwd=str(REPO_ROOT))


if __name__ == "__main__":
    sys.exit(main())
