#!/usr/bin/env python3
"""Start (or dry-run) the Phase 1A Gantry compose stack.

Prints every mount and whether it is read-only, the published port and bind
address, and which compose profiles are on. Always writes a log under
``GANTRY_START_LOG`` when set, otherwise ``data/gantry-start.log``.

Ensures a local ``workspaces/`` directory exists for operators who switch back
to a bind mount override; the default compose uses the named volume
``gantry-workspaces`` instead (B2).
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
DEFAULT_LOG = Path(
    (os.environ.get("GANTRY_START_LOG") or "").strip()
    or str(REPO_ROOT / "data" / "gantry-start.log")
)
WORKSPACES_DIR = REPO_ROOT / "workspaces"


def _env(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip() or default


def _profiles(cli_profiles: list[str]) -> list[str]:
    if cli_profiles:
        return cli_profiles
    raw = _env("COMPOSE_PROFILES", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def _ensure_workspaces(dry_run: bool) -> list[str]:
    """Create ./workspaces if missing (for bind-mount overrides / local tools)."""
    lines: list[str] = []
    if WORKSPACES_DIR.exists():
        lines.append(f"workspaces_dir={WORKSPACES_DIR} (exists)")
        return lines
    if dry_run:
        lines.append(
            f"workspaces_dir={WORKSPACES_DIR} (missing; would create before compose up)"
        )
        return lines
    WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)
    lines.append(f"workspaces_dir={WORKSPACES_DIR} (created)")
    return lines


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
    gantry_env = _env("GANTRY_ENV", "")
    lines = [
        f"compose_file={COMPOSE_FILE}",
        f"published_bind={bind}",
        f"published_port={port}",
        f"published_url=http://{bind}:{port}/",
        f"profiles={','.join(profiles) if profiles else '(none)'}",
        f"runner_adapter={adapter}",
        f"gantry_env={gantry_env or '(unset)'}",
        "only_published_service=gantry-web",
        "admin_docker=off (GANTRY_DOCKER_HOST unset by default)",
        "connectors=off openrouter=off",
        "networks: gantry-internal (internal:true, api/runner/apply/ollama+web); "
        "gantry-edge NOT internal (gantry-web only, published UI)",
        "FORWARDED_ALLOW_IPS=172.31.0.10 (gantry-web on internal)",
    ]
    if adapter == "mock":
        lines.append(
            "warning=MOCK_ADAPTER_ACTIVE "
            "(requires GANTRY_ENV=dev|test|local; use GANTRY_RUNNER_ADAPTER=grok otherwise)"
        )
    for line in config_raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("source:") or stripped.startswith("target:"):
            lines.append(f"compose:{stripped}")
        if "read_only:" in stripped or stripped == "read_only: true":
            lines.append(f"compose:{stripped}")
        if stripped.startswith("- type:") or stripped.startswith("type:"):
            lines.append(f"compose:{stripped}")
    lines.extend(
        [
            "mount: gantry-data volume -> /app/data (rw, api)",
            "mount: gantry-worktrees -> /var/lib/gantry/worktrees "
            "(ro api+runner; rw apply only)",
            "mount: gantry-workspaces named volume -> /workspaces:ro "
            "(api/runner/apply; avoids missing-dir bind failure)",
            "no_mount: /var/run/docker.sock",
            "no_network_mode: host",
            "no_extra_hosts: host.docker.internal "
            "(use docker-compose.egress.yml to opt in)",
            "tokens: GANTRY_RUNNER_TOKEN + GANTRY_APPLY_TOKEN required (blank refused)",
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
    workspace_lines = _ensure_workspaces(dry_run=args.dry_run)
    inspected = _inspect_compose()
    lines = workspace_lines + _summarize(inspected.get("raw") or "", profiles)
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

    try:
        from backend.services.runner.internal_auth import (
            MissingInternalTokenError,
            validate_token_pair,
        )

        validate_token_pair()
    except MissingInternalTokenError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - import path for bare script
        missing = [
            name
            for name in ("GANTRY_RUNNER_TOKEN", "GANTRY_APPLY_TOKEN")
            if not (os.environ.get(name) or "").strip()
        ]
        if missing:
            print(
                "error: set "
                + " and ".join(missing)
                + " before compose up (blank tokens are refused)",
                file=sys.stderr,
            )
            return 2
        print(f"error: token validation failed: {exc}", file=sys.stderr)
        return 2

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
