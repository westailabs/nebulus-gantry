#!/usr/bin/env python3
"""Fail-closed network isolation gate for Gantry work containers.

Work containers must sit only on ``gantry-internal`` (``internal: true``).
``gantry-web`` is the control proxy and may also join ``gantry-edge``.
Static checks read compose YAML. Live checks use docker inspect JSON.
The live probe is injected in tests so Docker is not required.
"""
from __future__ import annotations

import errno
import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Any, Protocol

import yaml

WORK_NETWORK = "gantry-internal"
CONTROL_SERVICES = frozenset({"gantry-web"})
LTM_CONTAINERS = ("shared-neo4j", "shared-rag")
LTM_NETWORKS = ("neo4j-shared_default", "shared-rag_default")
FORBIDDEN_HOST_MARKERS = (
    "host.docker.internal",
    "host-gateway",
    "host.lima.internal",
)
FORBIDDEN_CAPS = frozenset({"NET_ADMIN", "NET_RAW", "ALL"})
FORBIDDEN_NETWORK_MODES = frozenset({"host", "bridge", "default"})
PUBLIC_PROBE = ("1.1.1.1", 443)
COLIMA_HOST_NAME = "host.lima.internal"
COLIMA_HOST_IP = "192.168.5.2"
PROBE_IMAGE = "nebulus-gantry-backend:local"
PROBE_TIMEOUT_SECONDS = 2

PROBE_PY = r"""
import errno, socket, sys

TIMEOUT = 2
ISOLATED = {
    errno.EHOSTUNREACH,
    errno.ENETUNREACH,
    errno.ETIMEDOUT,
    errno.EADDRNOTAVAIL,
}

def reachable(host, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.connect((host, int(port)))
        return True
    except socket.timeout:
        return False
    except socket.gaierror:
        return False
    except ConnectionRefusedError:
        return True
    except OSError as exc:
        if exc.errno in ISOLATED:
            return False
        if exc.errno == errno.ECONNREFUSED:
            return True
        return True
    finally:
        sock.close()

failed = []
for item in sys.argv[1:]:
    host, port = item.rsplit(":", 1)
    if reachable(host, port):
        failed.append(item)
if failed:
    sys.stderr.write("reachable " + " ".join(failed) + "\n")
    sys.exit(1)
"""


class DockerView(Protocol):
    def inspect_network(self, name: str) -> dict | None:
        raise NotImplementedError

    def list_gantry_containers(self) -> list[dict]:
        raise NotImplementedError

    def inspect_container(self, name: str) -> dict | None:
        raise NotImplementedError

    def probe(
        self, network: str, targets: list[tuple[str, int]]
    ) -> list[dict]:
        raise NotImplementedError


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _deep_merge(base: Any, overlay: Any) -> Any:
    if isinstance(base, dict) and isinstance(overlay, dict):
        merged = dict(base)
        for key, value in overlay.items():
            if key in merged:
                merged[key] = _deep_merge(merged[key], value)
            else:
                merged[key] = value
        return merged
    return overlay


def merge_compose_files(paths: list[Path]) -> dict:
    merged: dict = {"services": {}, "networks": {}, "volumes": {}}
    for path in paths:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        merged = _deep_merge(merged, data)
    return merged


def _service_networks(spec: dict) -> list[str]:
    nets = spec.get("networks")
    if nets is None:
        return []
    if isinstance(nets, dict):
        return list(nets.keys())
    if isinstance(nets, list):
        names = []
        for item in nets:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                names.extend(item.keys())
        return names
    return []


def _is_work_service(name: str) -> bool:
    return name not in CONTROL_SERVICES


def _volume_mentions_sock(volumes: Any) -> bool:
    for item in _as_list(volumes):
        text = item if isinstance(item, str) else json.dumps(item)
        if "docker.sock" in text:
            return True
    return False


def _extra_hosts_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return " ".join(f"{k}:{v}" for k, v in value.items())
    return " ".join(str(item) for item in _as_list(value))


def _check_compose_hardening(name: str, spec: dict) -> list[str]:
    failures: list[str] = []
    extra = _extra_hosts_text(spec.get("extra_hosts"))
    extra_l = extra.lower()
    if extra:
        failures.append(f"check4: {name} has extra_hosts entries")
    for marker in FORBIDDEN_HOST_MARKERS:
        if marker in extra_l:
            failures.append(f"check4: {name} extra_hosts includes {marker}")
    if spec.get("privileged") is True:
        failures.append(f"check5: {name} is privileged")
    for cap in _as_list(spec.get("cap_add")):
        cap_name = str(cap).upper().replace("CAP_", "")
        if cap_name in FORBIDDEN_CAPS:
            failures.append(f"check5: {name} adds {cap_name}")
    if _volume_mentions_sock(spec.get("volumes")):
        failures.append(f"check5: {name} mounts docker.sock")
    return failures


def _check_compose_networks(name: str, spec: dict) -> list[str]:
    failures: list[str] = []
    mode = str(spec.get("network_mode") or "").strip()
    attached = _service_networks(spec)
    if _is_work_service(name):
        if mode in FORBIDDEN_NETWORK_MODES or mode.startswith("container:"):
            failures.append(
                f"check2: work container {name} uses network_mode {mode}"
            )
        if attached and attached != [WORK_NETWORK]:
            failures.append(
                f"check2: work container {name} must attach only to "
                f"{WORK_NETWORK} (got {attached})"
            )
        if not attached and not mode:
            failures.append(
                f"check2: work container {name} has no {WORK_NETWORK} attachment"
            )
    for net in attached:
        if net in LTM_NETWORKS:
            failures.append(f"check3: {name} is attached to LTM network {net}")
    return failures


def _check_compose_service(name: str, spec: dict) -> list[str]:
    return _check_compose_hardening(name, spec) + _check_compose_networks(
        name, spec
    )


def check_compose_static(compose: dict) -> list[str]:
    failures: list[str] = []
    networks = compose.get("networks") or {}
    internal = networks.get(WORK_NETWORK) or {}
    if internal.get("internal") is not True:
        failures.append(
            f"check1: compose network {WORK_NETWORK} must set internal: true"
        )
    services = compose.get("services") or {}
    for name, spec in services.items():
        failures.extend(_check_compose_service(name, spec or {}))
    return failures


def check_network_internal(network: dict | None) -> list[str]:
    if not network:
        return [f"check1: docker network inspect {WORK_NETWORK} failed"]
    if network.get("Internal") is not True:
        return [
            f"check1: docker network inspect {WORK_NETWORK} shows Internal="
            f"{network.get('Internal')!r}, expected true"
        ]
    return []


def _container_service(inspect: dict) -> str:
    labels = (inspect.get("Config") or {}).get("Labels") or {}
    service = labels.get("com.docker.compose.service") or ""
    if service:
        return service
    name = (inspect.get("Name") or "").lstrip("/")
    for candidate in (
        "gantry-web",
        "gantry-api",
        "gantry-runner",
        "gantry-apply",
        "ollama-init",
        "ollama",
    ):
        if candidate in name:
            return candidate
    return name


def _container_networks(inspect: dict) -> list[str]:
    nets = ((inspect.get("NetworkSettings") or {}).get("Networks") or {})
    return list(nets.keys())


def check_work_attachments(containers: list[dict]) -> list[str]:
    failures: list[str] = []
    for inspect in containers:
        service = _container_service(inspect)
        if not _is_work_service(service):
            continue
        host = inspect.get("HostConfig") or {}
        mode = str(host.get("NetworkMode") or "")
        if (
            mode in FORBIDDEN_NETWORK_MODES
            or mode.startswith("container:")
        ):
            failures.append(
                f"check2: work container {service} uses network_mode {mode}"
            )
        attached = _container_networks(inspect)
        if attached != [WORK_NETWORK]:
            failures.append(
                f"check2: work container {service} must attach only to "
                f"{WORK_NETWORK} (got {attached})"
            )
    return failures


def check_ltm_separation(
    network: dict | None,
    gantry_containers: list[dict],
    ltm_containers: dict[str, dict | None],
) -> list[str]:
    failures: list[str] = []
    attached = (network or {}).get("Containers") or {}
    names = []
    for item in attached.values():
        if isinstance(item, dict):
            names.append(str(item.get("Name") or ""))
        else:
            names.append(str(item))
    for ltm_name in LTM_CONTAINERS:
        if any(ltm_name == n or n.endswith(ltm_name) for n in names):
            failures.append(
                f"check3: {ltm_name} is attached to {WORK_NETWORK}"
            )
        inspect = ltm_containers.get(ltm_name)
        if inspect:
            nets = _container_networks(inspect)
            if WORK_NETWORK in nets:
                failures.append(
                    f"check3: {ltm_name} is attached to {WORK_NETWORK}"
                )

    for inspect in gantry_containers:
        service = _container_service(inspect)
        nets = _container_networks(inspect)
        for ltm_net in LTM_NETWORKS:
            if ltm_net in nets:
                failures.append(
                    f"check3: Gantry container {service} is attached to "
                    f"LTM network {ltm_net}"
                )
        if _is_work_service(service) and len(nets) > 1:
            failures.append(
                f"check3: work container {service} bridges networks {nets}; "
                "only the control proxy may join a second network"
            )
    return failures


def check_extra_hosts(
    containers: list[dict], compose: dict | None = None
) -> list[str]:
    failures: list[str] = []
    if compose is not None:
        failures.extend(
            f for f in check_compose_static(compose) if f.startswith("check4:")
        )
    for inspect in containers:
        service = _container_service(inspect)
        extra = (inspect.get("HostConfig") or {}).get("ExtraHosts") or []
        text = _extra_hosts_text(extra).lower()
        if extra:
            failures.append(f"check4: {service} has extra_hosts entries")
        for marker in FORBIDDEN_HOST_MARKERS:
            if marker in text:
                failures.append(f"check4: {service} extra_hosts includes {marker}")
    # Preserve order, drop duplicates from compose+live overlap.
    seen: set[str] = set()
    unique: list[str] = []
    for item in failures:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _mount_texts(inspect: dict) -> list[str]:
    texts: list[str] = []
    host = inspect.get("HostConfig") or {}
    for bind in _as_list(host.get("Binds")):
        texts.append(str(bind))
    for mount in _as_list(inspect.get("Mounts")):
        if isinstance(mount, dict):
            texts.append(str(mount.get("Source") or ""))
            texts.append(str(mount.get("Destination") or ""))
        else:
            texts.append(str(mount))
    return texts


def check_privileges(containers: list[dict]) -> list[str]:
    failures: list[str] = []
    for inspect in containers:
        service = _container_service(inspect)
        if not _is_work_service(service):
            continue
        host = inspect.get("HostConfig") or {}
        if host.get("Privileged") is True:
            failures.append(f"check5: work container {service} is privileged")
        for cap in _as_list(host.get("CapAdd")):
            cap_name = str(cap).upper().replace("CAP_", "")
            if cap_name in FORBIDDEN_CAPS:
                failures.append(
                    f"check5: work container {service} has {cap_name}"
                )
        if any("docker.sock" in text for text in _mount_texts(inspect)):
            failures.append(
                f"check5: work container {service} mounts docker.sock"
            )
    return failures


def gateway_ip_from_network(network: dict | None) -> str:
    configs = ((network or {}).get("IPAM") or {}).get("Config") or []
    for item in configs:
        gateway = (item or {}).get("Gateway")
        if gateway:
            return str(gateway)
    return "172.31.0.1"


def probe_targets(gateway_ip: str) -> list[tuple[str, int]]:
    return [
        ("shared-neo4j", 7687),
        ("shared-neo4j", 7474),
        ("shared-rag", 8002),
        (gateway_ip, 80),
        (COLIMA_HOST_NAME, 80),
        (COLIMA_HOST_IP, 80),
        PUBLIC_PROBE,
    ]


def classify_connect_error(exc: BaseException) -> bool:
    """Return True if the error means the destination was reachable."""
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return False
    if isinstance(exc, socket.gaierror):
        return False
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, OSError):
        if exc.errno in {
            errno.EHOSTUNREACH,
            errno.ENETUNREACH,
            errno.ETIMEDOUT,
            errno.EADDRNOTAVAIL,
        }:
            return False
        if exc.errno == errno.ECONNREFUSED:
            return True
        return True
    return True


def evaluate_probe_results(results: list[dict]) -> list[str]:
    failures: list[str] = []
    for item in results:
        if item.get("reachable"):
            failures.append(
                f"check6: probe connected to {item.get('host')}:"
                f"{item.get('port')}"
            )
    return failures


def run_isolation_checks(*, compose: dict, docker: DockerView) -> list[str]:
    failures = check_compose_static(compose)
    network = docker.inspect_network(WORK_NETWORK)
    failures.extend(check_network_internal(network))
    containers = docker.list_gantry_containers()
    ltm = {name: docker.inspect_container(name) for name in LTM_CONTAINERS}
    if containers:
        failures.extend(check_work_attachments(containers))
        failures.extend(check_extra_hosts(containers, compose=None))
        failures.extend(check_privileges(containers))
    failures.extend(
        check_ltm_separation(
            network,
            gantry_containers=containers,
            ltm_containers=ltm,
        )
    )
    if network and network.get("Internal") is True:
        targets = probe_targets(gateway_ip_from_network(network))
        results = docker.probe(WORK_NETWORK, targets)
        failures.extend(evaluate_probe_results(results))
    # Unique, stable order.
    seen: set[str] = set()
    unique: list[str] = []
    for item in failures:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _compose_project_name(repo_root: Path) -> str:
    raw = (os.environ.get("COMPOSE_PROJECT_NAME") or "").strip()
    if raw:
        return raw
    name = repo_root.name.lower()
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_") or "gantry"


class DockerCLI:
    """Live docker CLI adapter used at start time."""

    def __init__(self, repo_root: Path):
        self.repo_root = repo_root

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args,
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
        )

    def inspect_network(self, name: str) -> dict | None:
        proc = self._run(["docker", "network", "inspect", name])
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            return None
        if isinstance(data, list):
            return data[0] if data else None
        if isinstance(data, dict):
            return data
        return None

    def inspect_container(self, name: str) -> dict | None:
        proc = self._run(["docker", "inspect", name])
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            return None
        if isinstance(data, list):
            return data[0] if data else None
        if isinstance(data, dict):
            return data
        return None

    def list_gantry_containers(self) -> list[dict]:
        project = _compose_project_name(self.repo_root)
        proc = self._run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"label=com.docker.compose.project={project}",
                "--format",
                "{{.Names}}",
            ]
        )
        if proc.returncode != 0:
            return []
        containers: list[dict] = []
        for name in (proc.stdout or "").splitlines():
            name = name.strip()
            if not name:
                continue
            inspect = self.inspect_container(name)
            if inspect:
                containers.append(inspect)
        return containers

    def probe(
        self, network: str, targets: list[tuple[str, int]]
    ) -> list[dict]:
        args = [
            "docker",
            "run",
            "--rm",
            "--network",
            network,
            "--pull",
            "never",
            PROBE_IMAGE,
            "python3",
            "-c",
            PROBE_PY,
        ]
        args.extend(f"{host}:{port}" for host, port in targets)
        proc = self._run(args)
        if proc.returncode == 0:
            return [
                {"host": host, "port": port, "reachable": False}
                for host, port in targets
            ]
        output = (proc.stderr or "") + (proc.stdout or "")
        results = []
        for host, port in targets:
            token = f"{host}:{port}"
            reachable = token in output or proc.returncode != 0
            # Fail closed: a non-zero probe with no parseable output still
            # counts as a successful forbidden connection.
            if proc.returncode != 0 and "reachable " not in output:
                reachable = True
            results.append(
                {"host": host, "port": port, "reachable": reachable}
            )
        if proc.returncode != 0 and not any(r["reachable"] for r in results):
            results.append(
                {
                    "host": "probe",
                    "port": 0,
                    "reachable": True,
                }
            )
        return results
