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
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
DEFAULT_LOG = Path(
    (os.environ.get("GANTRY_START_LOG") or "").strip()
    or str(REPO_ROOT / "data" / "gantry-start.log")
)
WORKSPACES_DIR = REPO_ROOT / "workspaces"
DEFAULT_FW_GATE = Path.home() / ".nebulus" / "bin" / "colima_vm_firewall_gate.py"
DEFAULT_FW_GATE_TIMEOUT_SECONDS = 30
MAX_FW_GATE_TIMEOUT_SECONDS = 300
FW_SKIP_AUDIT_ACTION = "gantry.fw_gate_skipped"

logger = logging.getLogger("gantry_start")

# Stdlib-only pair check (R4-1 / Plumb R6-3). Import after sys.path so
# ``./scripts/gantry-start`` works with PYTHONPATH unset.
from backend.services.token_pair import (  # noqa: E402
    MissingInternalTokenError,
    validate_token_pair,
)


def _env(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip() or default


def _fw_gate_path() -> Path:
    raw = (os.environ.get("GANTRY_FW_GATE_PATH") or "").strip()
    return Path(raw) if raw else DEFAULT_FW_GATE


def _fw_gate_timeout_seconds() -> int:
    raw = (os.environ.get("GANTRY_FW_GATE_TIMEOUT_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_FW_GATE_TIMEOUT_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_FW_GATE_TIMEOUT_SECONDS
    if value < 1 or value > MAX_FW_GATE_TIMEOUT_SECONDS:
        return DEFAULT_FW_GATE_TIMEOUT_SECONDS
    return value


def _compose_project_name() -> str:
    raw = (os.environ.get("COMPOSE_PROJECT_NAME") or "").strip()
    if raw:
        return raw
    name = REPO_ROOT.name.lower()
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_") or "gantry"


_VOLUME_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
SKIP_AUDIT_IMAGE = "nebulus-gantry-backend:local"
API_UID = 10001
API_GID = 10001
DEFAULT_SKIP_AUDIT_USER = f"{API_UID}:{API_GID}"


def _validate_volume_name(name: str) -> str:
    if "/" in name or "\\" in name or not _VOLUME_NAME_RE.fullmatch(name):
        raise RuntimeError(
            f"invalid GANTRY_DATA_VOLUME {name!r}: expected a plain docker volume name"
        )
    return name


def _data_volume_name() -> str:
    explicit = (os.environ.get("GANTRY_DATA_VOLUME") or "").strip()
    if explicit:
        return _validate_volume_name(explicit)
    return _validate_volume_name(f"{_compose_project_name()}_gantry-data")


_SKIP_AUDIT_PY = r"""
import sqlite3
import sys

db_path, timestamp, action, detail = sys.argv[1:5]
conn = sqlite3.connect(db_path)
try:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY,
            timestamp DATETIME NOT NULL,
            user_id INTEGER,
            user_email VARCHAR(255),
            action VARCHAR(64) NOT NULL,
            resource_type VARCHAR(64),
            resource_id INTEGER,
            doc_ids TEXT,
            query_text TEXT,
            detail TEXT,
            ip_address VARCHAR(64)
        )
        '''
    )
    conn.execute(
        "INSERT INTO audit_events (timestamp, action, detail) VALUES (?, ?, ?)",
        (timestamp, action, detail),
    )
    conn.commit()
finally:
    conn.close()
import os
st = os.stat(db_path)
if os.geteuid() == 0:
    os.chown(db_path, 10001, 10001)
    st = os.stat(db_path)
if os.geteuid() in (0, 10001) and (st.st_uid != 10001 or st.st_gid != 10001):
    sys.stderr.write("gantry.db must be owned by the API user 10001:10001\n")
    sys.exit(1)
"""


def _skip_audit_image() -> str:
    image = SKIP_AUDIT_IMAGE
    if not image or image.startswith("-"):
        raise RuntimeError("skip-audit image name must not start with '-'")
    return image


def _skip_audit_user() -> str:
    """API uid:gid from the image USER, never root."""
    image = _skip_audit_image()
    try:
        proc = subprocess.run(
            ["docker", "inspect", "--format", "{{.Config.User}}", image],
            capture_output=True,
            text=True,
        )
    except OSError:
        proc = None
    user = (proc.stdout or "").strip() if proc is not None and proc.returncode == 0 else ""
    if not user or user in {"0", "0:0", "root", "root:root"} or user.startswith("-"):
        user = DEFAULT_SKIP_AUDIT_USER
    return user


def _write_fw_skip_audit() -> None:
    """Write the skip row into the API audit DB via a short-lived docker run.

    Host-side volume mountpoints are not visible on Colima, so the write
    mounts ``gantry-data`` into a throwaway container. Fail closed on error.
    """
    volume = _data_volume_name()
    subprocess.check_call(
        ["docker", "volume", "create", volume],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    detail = json.dumps(
        {
            "reason": "GANTRY_SKIP_FW_GATE=1",
            "gate_path": str(_fw_gate_path()),
            "volume": volume,
        }
    )
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pull",
            "never",
            "--user",
            _skip_audit_user(),
            "-v",
            f"{volume}:/app/data",
            _skip_audit_image(),
            "python3",
            "-c",
            _SKIP_AUDIT_PY,
            "/app/data/gantry.db",
            datetime.now(timezone.utc).isoformat(),
            FW_SKIP_AUDIT_ACTION,
            detail,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "docker run failed").strip()
        raise RuntimeError(err)


def _append_log_line(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _run_firewall_gate(log_path: Path | None = None) -> int:
    """Run Bosun's Colima VM firewall gate before compose up (fail closed).

    ``GANTRY_SKIP_FW_GATE=1`` (exact value) is an explicit opt-out for
    non-Nebulus hosts only. ``true`` / ``yes`` do not skip.
    """
    skip = os.environ.get("GANTRY_SKIP_FW_GATE") or ""
    if skip == "1":
        warning = (
            "WARNING: GANTRY_SKIP_FW_GATE=1 — skipping the Colima VM "
            "firewall gate. This opt-out is only for non-Nebulus dev hosts "
            "and is never the default."
        )
        logger.warning(warning)
        print(warning, file=sys.stderr)
        if log_path is not None:
            _append_log_line(log_path, warning)
        try:
            _write_fw_skip_audit()
        except Exception as exc:
            err = (
                f"error: failed to write firewall-gate skip audit: {exc}; "
                "refusing to start (fail closed)."
            )
            print(err, file=sys.stderr)
            if log_path is not None:
                _append_log_line(log_path, err)
            return 2
        return 0
    gate = _fw_gate_path()
    if not gate.is_file():
        print(
            f"error: firewall gate not found at {gate} "
            "(set GANTRY_FW_GATE_PATH or install "
            "~/.nebulus/bin/colima_vm_firewall_gate.py). "
            "Refusing to start (fail closed).",
            file=sys.stderr,
        )
        return 2
    print(f"firewall_gate={gate}")
    timeout = _fw_gate_timeout_seconds()
    try:
        rc = subprocess.call(
            [sys.executable, str(gate)],
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(
            f"error: firewall gate {gate} timed out after {timeout}s; "
            "refusing compose up (fail closed).",
            file=sys.stderr,
        )
        return 2
    if rc != 0:
        print(
            f"error: firewall gate {gate} exited {rc}; "
            "refusing compose up (fail closed).",
            file=sys.stderr,
        )
        return rc if rc != 0 else 2
    return 0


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


def _compose_file_args(compose_files: list[Path]) -> list[str]:
    args: list[str] = []
    for path in compose_files:
        args.extend(["-f", str(path)])
    return args


def _resolve_compose_files(cli_files: list[str]) -> list[Path]:
    if not cli_files:
        return [COMPOSE_FILE]
    resolved: list[Path] = []
    for raw in cli_files:
        path = Path(raw)
        if not path.is_absolute():
            path = (REPO_ROOT / path).resolve()
        resolved.append(path)
    return resolved


def _inspect_compose(compose_files: list[Path] | None = None) -> dict:
    """Best-effort parse of mounts/ports from `docker compose config`."""
    files = compose_files or [COMPOSE_FILE]
    cmd = ["docker", "compose", *_compose_file_args(files), "config"]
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
    parser.add_argument(
        "-f",
        "--compose-file",
        action="append",
        default=[],
        help="Compose file to include (repeatable), e.g. docker-compose.egress.yml",
    )
    args = parser.parse_args(argv)

    compose_files = _resolve_compose_files(list(args.compose_file))
    profiles = _profiles(list(args.profile))
    workspace_lines = _ensure_workspaces(dry_run=args.dry_run)
    inspected = _inspect_compose(compose_files)
    lines = workspace_lines + _summarize(inspected.get("raw") or "", profiles)
    lines.append(
        "compose_files=" + ",".join(str(path) for path in compose_files)
    )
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

    # Stdlib-only pair check (R4-1) — must not import FastAPI/internal_auth.
    try:
        validate_token_pair()
    except MissingInternalTokenError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    gate_rc = _run_firewall_gate(log_path)
    if gate_rc != 0:
        return gate_rc

    cmd = ["docker", "compose", *_compose_file_args(compose_files)]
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
