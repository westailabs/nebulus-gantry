#!/usr/bin/env python3
"""Fail-closed network isolation gate for Gantry work containers.

Work containers must sit only on ``gantry-internal`` (``internal: true``).
``gantry-web`` is the control proxy and may also join ``gantry-edge``.
Compose is read with ``docker compose config --format json`` (stdlib only).
Live checks use docker inspect JSON. The live probe is injected in tests.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Protocol

WORK_NETWORK = "gantry-internal"
CONTROL_SERVICE = "gantry-web"
CONTROL_IMAGE = "nebulus-gantry-web:local"
LTM_CONTAINERS = ("shared-neo4j", "shared-rag")
LTM_NETWORKS = ("neo4j-shared_default", "shared-rag_default")
FORBIDDEN_HOST_MARKERS = (
    "host.docker.internal",
    "host-gateway",
    "host.lima.internal",
)
FORBIDDEN_CAPS = frozenset({"NET_ADMIN", "NET_RAW", "ALL"})
PUBLIC_PROBE = ("1.1.1.1", 443)
COLIMA_HOST_NAME = "host.lima.internal"
COLIMA_HOST_IP = "192.168.5.2"
PROBE_IMAGE = "nebulus-gantry-backend:local"
PROBE_HOST_PORTS = (7474, 7687, 8000, 8002, 8003, 3001, 4000)
GATEWAY_CANARY_PORT = 22
GATEWAY_EXTRA_PORTS = (GATEWAY_CANARY_PORT, 2375, 2376)
GATEWAY_MODE_KEY = "com.docker.network.bridge.gateway_mode_ipv4"
GATEWAY_MODE_V6_KEY = "com.docker.network.bridge.gateway_mode_ipv6"
NAME_TARGETS = frozenset({"shared-neo4j", "shared-rag", COLIMA_HOST_NAME})
LTM_IP_PORTS = {
    "shared-neo4j": (7474, 7687),
    "shared-rag": (8002,),
}
LTM_NETWORK_CONTAINERS = {
    "neo4j-shared_default": "shared-neo4j",
    "shared-rag_default": "shared-rag",
}
PROBE_STATUSES = frozenset(
    {
        "open",
        "refused",
        "unreachable",
        "timeout",
        "nxdomain",
        "dns_again",
        "dns_error",
        "error",
    }
)
DOCKER_TIMEOUT_SECONDS = 30
COMPOSE_TIMEOUT_SECONDS = 300
SOCK_PARENTS = frozenset({"/var/run", "/run"})

PROBE_PY = r"""
import errno, socket, sys

TIMEOUT = 2
UNREACHABLE = {
    errno.EHOSTUNREACH,
    errno.ENETUNREACH,
    errno.EADDRNOTAVAIL,
}


def outcome(host, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.connect((host, int(port)))
        return "open"
    except socket.timeout:
        return "timeout"
    except socket.gaierror as exc:
        # NXDOMAIN (EAI_NONAME) and temporary failure (EAI_AGAIN) are
        # reported separately; the gate decides whether they are isolated.
        if exc.errno == socket.EAI_NONAME:
            return "nxdomain"
        if exc.errno == getattr(socket, "EAI_AGAIN", -3):
            return "dns_again"
        return "dns_error"
    except ConnectionRefusedError:
        return "refused"
    except OSError as exc:
        if exc.errno == errno.ETIMEDOUT:
            return "timeout"
        if exc.errno in UNREACHABLE:
            return "unreachable"
        if exc.errno == errno.ECONNREFUSED:
            return "refused"
        return "error"
    finally:
        sock.close()


# One RESULT line per target. Exit 0 whenever the probe ran; a nonzero exit
# means the probe crashed and the gate fails closed.
for item in sys.argv[1:]:
    host, port = item.rsplit(":", 1)
    sys.stdout.write("RESULT %s %s\n" % (item, outcome(host, port)))
sys.stdout.flush()
"""


class IsolationGateError(RuntimeError):
    """Docker or compose inspection failed closed."""


class DockerView(Protocol):
    def inspect_network(self, name: str) -> dict | None:
        raise NotImplementedError

    def list_internal_containers(self) -> list[dict]:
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
    return name != CONTROL_SERVICE


def _norm_path(path: str) -> str:
    text = (path or "").strip()
    if not text:
        return ""
    return os.path.normpath(text)


def mount_exposes_docker_sock(source: str, dest: str = "") -> bool:
    for raw in (source, dest):
        normalized = _norm_path(str(raw or ""))
        if not normalized:
            continue
        if os.path.basename(normalized) == "docker.sock":
            return True
        if normalized in SOCK_PARENTS:
            return True
    return False


def _volume_mentions_sock(volumes: Any) -> bool:
    for item in _as_list(volumes):
        if isinstance(item, str):
            parts = item.split(":")
            source = parts[0] if parts else ""
            dest = parts[1] if len(parts) > 1 else ""
            if mount_exposes_docker_sock(source, dest):
                return True
            continue
        if isinstance(item, dict):
            source = str(item.get("source") or item.get("Source") or "")
            dest = str(item.get("target") or item.get("Destination") or "")
            if mount_exposes_docker_sock(source, dest):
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
        if mode:
            failures.append(
                f"check2: work container {name} uses network_mode {mode}"
            )
        if WORK_NETWORK not in attached:
            failures.append(
                f"check2: work container {name} has no {WORK_NETWORK} attachment"
            )
        elif attached != [WORK_NETWORK]:
            failures.append(
                f"check2: work container {name} must attach only to "
                f"{WORK_NETWORK} (got {attached})"
            )
    for net in attached:
        if net in LTM_NETWORKS:
            failures.append(f"check3: {name} is attached to LTM network {net}")
    return failures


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
        spec = spec or {}
        failures.extend(_check_compose_hardening(name, spec))
        failures.extend(_check_compose_networks(name, spec))
    return failures


def check_gateway_mode_isolated(network: dict | None) -> list[str]:
    """Require live gantry-internal to be internal with isolated gateway mode."""
    if not network:
        return [f"check1: docker network inspect {WORK_NETWORK} failed"]
    failures: list[str] = []
    if network.get("Internal") is not True:
        failures.append(
            f"check1: docker network inspect {WORK_NETWORK} shows Internal="
            f"{network.get('Internal')!r}, expected true"
        )
    options = network.get("Options") or {}
    mode = options.get(GATEWAY_MODE_KEY)
    if mode != "isolated":
        failures.append(
            f"check1: {WORK_NETWORK} option {GATEWAY_MODE_KEY}="
            f"{mode!r}, expected 'isolated'"
        )
    if network.get("EnableIPv6") is True:
        mode6 = options.get(GATEWAY_MODE_V6_KEY)
        if mode6 != "isolated":
            failures.append(
                f"check1: {WORK_NETWORK} has IPv6 enabled and "
                f"{GATEWAY_MODE_V6_KEY}={mode6!r}, expected 'isolated'"
            )
    return failures


def gateway_mode_is_isolated(network: dict | None) -> bool:
    return bool(network) and not check_gateway_mode_isolated(network)


def check_network_internal(network: dict | None) -> list[str]:
    if not network:
        return [f"check1: docker network inspect {WORK_NETWORK} failed"]
    if network.get("Internal") is not True:
        return [
            f"check1: docker network inspect {WORK_NETWORK} shows Internal="
            f"{network.get('Internal')!r}, expected true"
        ]
    return []


def _container_labels(inspect: dict) -> dict:
    return (inspect.get("Config") or {}).get("Labels") or {}


def _container_image(inspect: dict) -> str:
    return str((inspect.get("Config") or {}).get("Image") or "")


def _container_name(inspect: dict) -> str:
    return (inspect.get("Name") or "").lstrip("/")


def is_control_container(inspect: dict) -> bool:
    labels = _container_labels(inspect)
    if labels.get("com.docker.compose.service") != CONTROL_SERVICE:
        return False
    image = _container_image(inspect)
    if image != CONTROL_IMAGE and not image.endswith("/" + CONTROL_IMAGE):
        return False
    name = _container_name(inspect)
    return bool(
        re.search(rf"(^|[-_]){re.escape(CONTROL_SERVICE)}([-_]|$)", name)
    )


def _container_service(inspect: dict) -> str:
    labels = _container_labels(inspect)
    service = str(labels.get("com.docker.compose.service") or "")
    if service:
        return service
    return _container_name(inspect)


def _container_networks(inspect: dict) -> list[str]:
    nets = ((inspect.get("NetworkSettings") or {}).get("Networks") or {})
    return list(nets.keys())


def check_work_attachments(containers: list[dict]) -> list[str]:
    failures: list[str] = []
    for inspect in containers:
        service = _container_service(inspect)
        host = inspect.get("HostConfig") or {}
        mode = str(host.get("NetworkMode") or "")
        attached = _container_networks(inspect)
        if is_control_container(inspect):
            if WORK_NETWORK not in attached:
                failures.append(
                    f"check2: control container {service} is not on {WORK_NETWORK}"
                )
            continue
        if mode in {"host", "bridge", "default"} or mode.startswith(
            ("container:", "service:")
        ):
            failures.append(
                f"check2: work container {service} uses network_mode {mode}"
            )
        if attached != [WORK_NETWORK]:
            failures.append(
                f"check2: work container {service} must attach only to "
                f"{WORK_NETWORK} (got {attached})"
            )
        labels = _container_labels(inspect)
        if labels.get("com.docker.compose.service") == CONTROL_SERVICE:
            failures.append(
                "check2: container claims gantry-web without the pinned "
                "name and image"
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
        if not is_control_container(inspect) and len(nets) > 1:
            failures.append(
                f"check3: work container {service} bridges networks {nets}; "
                "only the control proxy may join a second network"
            )
    return failures


def check_extra_hosts(containers: list[dict]) -> list[str]:
    failures: list[str] = []
    for inspect in containers:
        service = _container_service(inspect)
        extra = (inspect.get("HostConfig") or {}).get("ExtraHosts") or []
        text = _extra_hosts_text(extra).lower()
        if extra:
            failures.append(f"check4: {service} has extra_hosts entries")
        for marker in FORBIDDEN_HOST_MARKERS:
            if marker in text:
                failures.append(f"check4: {service} extra_hosts includes {marker}")
    return failures


def _mount_pairs(inspect: dict) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    host = inspect.get("HostConfig") or {}
    for bind in _as_list(host.get("Binds")):
        text = str(bind)
        parts = text.split(":")
        source = parts[0] if parts else ""
        dest = parts[1] if len(parts) > 1 else ""
        pairs.append((source, dest))
    for mount in _as_list(inspect.get("Mounts")):
        if isinstance(mount, dict):
            if str(mount.get("Type") or "").lower() == "tmpfs":
                continue
            pairs.append(
                (
                    str(mount.get("Source") or ""),
                    str(mount.get("Destination") or ""),
                )
            )
        else:
            pairs.append((str(mount), ""))
    return pairs


def check_privileges(containers: list[dict]) -> list[str]:
    failures: list[str] = []
    for inspect in containers:
        service = _container_service(inspect)
        host = inspect.get("HostConfig") or {}
        if host.get("Privileged") is True:
            failures.append(f"check5: container {service} is privileged")
        for cap in _as_list(host.get("CapAdd")):
            cap_name = str(cap).upper().replace("CAP_", "")
            if cap_name in FORBIDDEN_CAPS:
                failures.append(f"check5: container {service} has {cap_name}")
        if any(
            mount_exposes_docker_sock(source, dest)
            for source, dest in _mount_pairs(inspect)
        ):
            failures.append(f"check5: container {service} mounts docker.sock")
    return failures


def gateway_ip_from_network(network: dict | None) -> str | None:
    configs = ((network or {}).get("IPAM") or {}).get("Config") or []
    for item in configs:
        gateway = (item or {}).get("Gateway")
        if gateway:
            return str(gateway)
    return None


def probe_targets(
    gateway_ip: str, ltm_ips: dict[str, list[str]] | None = None
) -> list[tuple[str, int]]:
    targets: list[tuple[str, int]] = [
        ("shared-neo4j", 7687),
        ("shared-neo4j", 7474),
        ("shared-rag", 8002),
        PUBLIC_PROBE,
    ]
    for port in PROBE_HOST_PORTS + GATEWAY_EXTRA_PORTS:
        targets.append((gateway_ip, port))
    for host in (COLIMA_HOST_NAME, COLIMA_HOST_IP):
        for port in PROBE_HOST_PORTS:
            targets.append((host, port))
    for role, ips in sorted((ltm_ips or {}).items()):
        for ip in ips:
            for port in LTM_IP_PORTS.get(role, (8002,)):
                targets.append((ip, port))
    return targets


def parse_probe_output(
    output: str, targets: list[tuple[str, int]]
) -> tuple[list[dict], list[str]]:
    """Parse one RESULT line per target. Missing or bad lines fail closed."""
    seen: dict[str, str] = {}
    failures: list[str] = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[0] != "RESULT":
            continue
        token, status = parts[1], parts[2]
        if token in seen:
            failures.append(f"check6: duplicate probe result for {token}")
        if status not in PROBE_STATUSES:
            failures.append(f"check6: unknown probe status {status!r} for {token}")
        seen[token] = status
    results: list[dict] = []
    for host, port in targets:
        token = f"{host}:{port}"
        if token not in seen:
            failures.append(f"check6: probe reported no result for {token}")
            continue
        results.append({"host": host, "port": port, "status": seen[token]})
    return results, failures


def _status_of(item: dict) -> Any:
    if "status" in item:
        return item.get("status")
    # Legacy stub shape used by unit-test fakes.
    return "open" if item.get("reachable") else "unreachable"


def _score_gateway(status: Any, where: str, isolated: bool) -> str | None:
    if status in {"unreachable", "timeout"}:
        return None
    if status == "refused":
        if isolated:
            return None
        return (
            f"check6: connection refused from {where} without "
            "isolated gateway mode"
        )
    if status == "open":
        return f"check6: probe connected to {where}"
    return f"check6: probe result {status!r} for {where}"


def _score_strict_ip(status: Any, where: str) -> str | None:
    """LTM container IPs, the Colima host IP and the public IP."""
    if status in {"unreachable", "timeout"}:
        return None
    if status == "open":
        return f"check6: probe connected to {where}"
    if status == "refused":
        return f"check6: connection refused from {where}"
    return f"check6: probe result {status!r} for {where}"


def _score_name(status: Any, where: str, ip_probes_ok: bool) -> str | None:
    if status in {"nxdomain", "dns_again"}:
        if ip_probes_ok:
            return None
        return f"check6: {status} for {where} but an IP probe failed"
    if status in {"open", "refused", "unreachable", "timeout"}:
        return f"check6: name resolved for {where} ({status})"
    if status == "dns_error":
        return f"check6: DNS error other than NXDOMAIN or EAI_AGAIN for {where}"
    return f"check6: probe result {status!r} for {where}"


def evaluate_probe_results(
    results: list[dict],
    *,
    gateway_ip: str | None = None,
    ltm_ips: set[str] | None = None,
    gateway_isolated: bool = False,
) -> list[str]:
    """Score each target on its own result.

    Gateway: open fails. unreachable / timeout isolated. refused is isolated
    only when the live network is internal with gateway mode isolated.
    Port 22 on the gateway is a required canary and must not be open.
    LTM container IPs, 192.168.5.2 and 1.1.1.1: must be unreachable or
    time out. Names (LTM names, host.lima.internal): NXDOMAIN or EAI_AGAIN
    is isolated only when every IP probe above passed; a name that resolves
    fails. Anything else fails closed.
    """
    ltm_ips = ltm_ips or set()
    strict_ips = set(ltm_ips) | {COLIMA_HOST_IP, PUBLIC_PROBE[0]}
    failures: list[str] = []
    ip_failures: list[str] = []
    name_results: list[tuple[str, Any]] = []
    saw_canary = False

    for item in results:
        host = str(item.get("host"))
        port = item.get("port")
        status = _status_of(item)
        where = f"{host}:{port}"
        if host in NAME_TARGETS:
            name_results.append((where, status))
        elif host == gateway_ip:
            saw_canary = saw_canary or port == GATEWAY_CANARY_PORT
            failure = _score_gateway(
                status, f"{where} (gateway)", gateway_isolated
            )
            if failure:
                failures.append(failure)
        elif host in strict_ips:
            label = " (LTM container IP)" if host in ltm_ips else ""
            failure = _score_strict_ip(status, where + label)
            if failure:
                ip_failures.append(failure)
        elif status not in {"unreachable", "timeout"}:
            failures.append(f"check6: probe result {status!r} for {where}")

    failures.extend(ip_failures)
    if gateway_ip and not saw_canary:
        failures.append(
            f"check6: gateway canary {gateway_ip}:{GATEWAY_CANARY_PORT} "
            "was not probed"
        )
    for where, status in name_results:
        failure = _score_name(status, where, not ip_failures)
        if failure:
            failures.append(failure)
    return failures


def _unique(failures: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for item in failures:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _list_containers_or_fail(
    docker: DockerView, require_containers: bool
) -> tuple[list[dict], list[str]]:
    failures: list[str] = []
    try:
        containers = docker.list_internal_containers()
    except Exception as exc:
        return [], [f"check2: listing containers failed: {exc}"]
    if require_containers and not containers:
        failures.append(
            "check2: no containers attached to gantry-internal after create"
        )
    return containers, failures


def _inspect_ltm(docker: DockerView) -> tuple[dict, list[str]]:
    ltm: dict = {}
    failures: list[str] = []
    for name in LTM_CONTAINERS:
        try:
            ltm[name] = docker.inspect_container(name)
        except Exception as exc:
            failures.append(f"check3: inspect {name} failed: {exc}")
            ltm[name] = None
    return ltm, failures


def ltm_ips_from_networks(
    docker: DockerView,
) -> tuple[dict[str, list[str]], list[str]]:
    """LTM container IPs from network inspect (Containers[].IPv4Address only)."""
    found: dict[str, list[str]] = {}
    failures: list[str] = []
    for net_name, role in LTM_NETWORK_CONTAINERS.items():
        try:
            net = docker.inspect_network(net_name)
        except Exception as exc:
            failures.append(f"check6: inspect {net_name} failed: {exc}")
            continue
        ips: list[str] = []
        for item in ((net or {}).get("Containers") or {}).values():
            if not isinstance(item, dict):
                continue
            addr = str(item.get("IPv4Address") or "").split("/")[0].strip()
            if addr:
                ips.append(addr)
        if not ips:
            failures.append(
                f"check6: no container IP found on LTM network {net_name}"
            )
        found[role] = sorted(set(ips))
    return found, failures


def _run_probe_check(
    docker: DockerView,
    network: dict | None,
    ltm: dict | None = None,
) -> list[str]:
    if not network or network.get("Internal") is not True:
        return []
    gateway = gateway_ip_from_network(network)
    if not gateway:
        return ["check6: docker network gateway IP is missing"]
    ltm_ips, ip_failures = ltm_ips_from_networks(docker)
    targets = probe_targets(gateway, ltm_ips)
    try:
        results = docker.probe(WORK_NETWORK, targets)
    except Exception as exc:
        return ip_failures + [f"check6: probe failed: {exc}"]
    flat = {ip for ips in ltm_ips.values() for ip in ips}
    return ip_failures + evaluate_probe_results(
        results,
        gateway_ip=gateway,
        ltm_ips=flat,
        gateway_isolated=gateway_mode_is_isolated(network),
    )


def run_isolation_checks(
    *,
    compose: dict,
    docker: DockerView,
    require_containers: bool = True,
) -> list[str]:
    failures = check_compose_static(compose)
    try:
        network = docker.inspect_network(WORK_NETWORK)
    except Exception as exc:
        return _unique(failures + [f"check1: network inspect failed: {exc}"])
    failures.extend(check_network_internal(network))
    failures.extend(check_gateway_mode_isolated(network))
    containers, list_failures = _list_containers_or_fail(
        docker, require_containers
    )
    failures.extend(list_failures)
    ltm, ltm_failures = _inspect_ltm(docker)
    failures.extend(ltm_failures)
    if containers:
        failures.extend(check_work_attachments(containers))
        failures.extend(check_extra_hosts(containers))
        failures.extend(check_privileges(containers))
    failures.extend(
        check_ltm_separation(
            network,
            gantry_containers=containers,
            ltm_containers=ltm,
        )
    )
    failures.extend(_run_probe_check(docker, network))
    return _unique(failures)


def compose_project_name(compose: dict) -> str:
    name = str(compose.get("name") or "").strip()
    if not name:
        raise IsolationGateError("compose config is missing project name")
    return name


def load_compose_config(
    compose_files: list[Path],
    profiles: list[str],
    repo_root: Path,
    extra_args: list[str] | None = None,
) -> dict:
    cmd = ["docker", "compose"]
    if extra_args:
        cmd.extend(extra_args)
    for path in compose_files:
        cmd.extend(["-f", str(path)])
    for profile in profiles:
        cmd.extend(["--profile", profile])
    cmd.extend(["config", "--format", "json"])
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=DOCKER_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise IsolationGateError("docker compose config timed out") from exc
    except OSError as exc:
        raise IsolationGateError(f"docker compose config failed: {exc}") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "compose config failed").strip()
        raise IsolationGateError(err)
    try:
        data = json.loads(proc.stdout or "")
    except json.JSONDecodeError as exc:
        raise IsolationGateError("docker compose config returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise IsolationGateError("docker compose config JSON must be an object")
    return data


class DockerCLI:
    """Live docker CLI adapter used at start time."""

    def __init__(self, repo_root: Path, project_name: str):
        self.repo_root = repo_root
        self.project_name = project_name

    def _run(
        self, args: list[str], timeout: int = DOCKER_TIMEOUT_SECONDS
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                args,
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise IsolationGateError(f"{' '.join(args)} timed out") from exc
        except OSError as exc:
            raise IsolationGateError(f"{' '.join(args)} failed: {exc}") from exc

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

    def list_internal_containers(self) -> list[dict]:
        proc = self._run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"network={WORK_NETWORK}",
                "--format",
                "{{.Names}}",
            ]
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "docker ps failed").strip()
            raise IsolationGateError(err)
        names = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
        network = self.inspect_network(WORK_NETWORK) or {}
        for item in (network.get("Containers") or {}).values():
            if isinstance(item, dict):
                cname = str(item.get("Name") or "").strip()
                if cname and cname not in names:
                    names.append(cname)
        containers: list[dict] = []
        for name in names:
            inspect = self.inspect_container(name)
            if not inspect:
                raise IsolationGateError(f"docker inspect {name} failed")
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
            "--cap-drop",
            "ALL",
            PROBE_IMAGE,
            "python3",
            "-c",
            PROBE_PY,
        ]
        args.extend(f"{host}:{port}" for host, port in targets)
        proc = self._run(args, timeout=COMPOSE_TIMEOUT_SECONDS)
        if proc.returncode != 0:
            # The probe exits 0 whenever it ran; nonzero means it crashed.
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            detail = err[-1] if err else "no output"
            raise IsolationGateError(
                f"probe crashed (exit {proc.returncode}): {detail}"
            )
        results, failures = parse_probe_output(proc.stdout or "", targets)
        for failure in failures:
            results.append(
                {"host": failure, "port": 0, "status": "probe_output_invalid"}
            )
        return results
