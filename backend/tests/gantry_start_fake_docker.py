"""Shared docker stub for gantry-start tests (no real Docker daemon)."""

FAKE_DOCKER = r'''#!/usr/bin/env python3
"""Fake docker CLI for gantry-start tests."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ARGS = sys.argv[1:]
LOG = os.environ.get("GANTRY_FAKE_DOCKER_LOG")


def _log() -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(" ".join(ARGS) + "\n")


def _project_containers():
    names = [
        "nebulus-gantry-gantry-web-1",
        "nebulus-gantry-gantry-api-1",
        "nebulus-gantry-gantry-runner-1",
        "nebulus-gantry-gantry-apply-1",
    ]
    if os.environ.get("GANTRY_FAKE_ROGUE_CONTAINER") == "1":
        names.append("rogue-on-internal")
    return names


def _inspect_payload(name: str) -> dict:
    service = "gantry-runner"
    image = "nebulus-gantry-backend:local"
    networks = {"gantry-internal": {}}
    privileged = False
    extra = None
    binds = []
    mounts = []
    cap_add = None
    labels = {}
    if "gantry-web" in name:
        service = "gantry-web"
        image = "nebulus-gantry-web:local"
        networks = {"gantry-edge": {}, "gantry-internal": {}}
        mounts = [{"Type": "tmpfs", "Source": "", "Destination": "/var/run"}]
    elif "gantry-api" in name:
        service = "gantry-api"
    elif "gantry-apply" in name:
        service = "gantry-apply"
    elif name == "rogue-on-internal":
        service = ""
        image = "busybox:1.36.1"
        networks = {"gantry-internal": {}, "bridge": {}}
    labels = {"com.docker.compose.service": service} if service else {}
    if os.environ.get("GANTRY_FAKE_PRIVILEGED") == "1" and service == "gantry-runner":
        privileged = True
    if os.environ.get("GANTRY_FAKE_WEB_PRIVILEGED") == "1" and service == "gantry-web":
        privileged = True
    if os.environ.get("GANTRY_FAKE_EXTRA_HOSTS") == "1" and service == "gantry-runner":
        extra = ["host.docker.internal:host-gateway"]
    if os.environ.get("GANTRY_FAKE_SECOND_NETWORK") == "1" and service == "gantry-runner":
        networks = {"gantry-internal": {}, "gantry-edge": {}}
    if os.environ.get("GANTRY_FAKE_DOCKER_SOCK") == "1" and service == "gantry-runner":
        binds = ["/var/run:/var/run"]
        mounts = [{"Type": "bind", "Source": "/var/run", "Destination": "/var/run"}]
    if os.environ.get("GANTRY_FAKE_WEB_LABEL_ONLY") == "1" and "gantry-web" in name:
        image = "evil/web:latest"
    return {
        "Name": "/" + name,
        "Config": {"Image": image, "Labels": labels, "User": "10001:10001"},
        "HostConfig": {
            "NetworkMode": "gantry-internal" if service != "gantry-web" else "gantry-edge",
            "Privileged": privileged,
            "CapAdd": cap_add,
            "ExtraHosts": extra,
            "Binds": binds,
        },
        "NetworkSettings": {"Networks": networks},
        "Mounts": mounts,
    }


def _compose_json() -> dict:
    egress = any("egress" in arg for arg in ARGS)
    services = {
        "gantry-web": {
            "image": "nebulus-gantry-web:local",
            "networks": {"gantry-edge": None, "gantry-internal": None},
        },
        "gantry-api": {
            "image": "nebulus-gantry-backend:local",
            "networks": {"gantry-internal": None},
        },
        "gantry-runner": {
            "image": "nebulus-gantry-backend:local",
            "networks": ["gantry-internal"],
        },
        "gantry-apply": {
            "image": "nebulus-gantry-backend:local",
            "networks": ["gantry-internal"],
        },
    }
    if egress:
        services["gantry-api"]["extra_hosts"] = [
            "host.docker.internal:host-gateway"
        ]
        services["gantry-api"]["networks"] = ["gantry-internal", "gantry-edge"]
        services["gantry-runner"]["networks"] = ["gantry-internal", "gantry-edge"]
    if os.environ.get("GANTRY_FAKE_COMPOSE_NETWORK_MODE"):
        services["gantry-runner"]["network_mode"] = os.environ[
            "GANTRY_FAKE_COMPOSE_NETWORK_MODE"
        ]
    return {
        "name": os.environ.get("GANTRY_FAKE_PROJECT_NAME") or "nebulus-gantry",
        "services": services,
        "networks": {
            "gantry-internal": {"internal": True, "name": "gantry-internal"},
            "gantry-edge": {"name": "gantry-edge"},
        },
    }


def main() -> int:
    _log()
    if not ARGS:
        return 0
    cmd = ARGS[0]
    rest = ARGS[1:]
    if cmd == "volume":
        mount = os.environ.get("GANTRY_FAKE_VOLUME_MOUNT") or ""
        if mount:
            Path(mount).mkdir(parents=True, exist_ok=True)
        print(os.environ.get("GANTRY_DATA_VOLUME") or "gantry-data")
        return 0
    if cmd == "network":
        if rest and rest[0] == "inspect":
            ltm_nets = {
                "neo4j-shared_default": ("shared-neo4j", "172.23.0.2/16"),
                "shared-rag_default": ("shared-rag-api", "172.20.0.3/16"),
            }
            target = rest[-1]
            if target in ltm_nets and os.environ.get("GANTRY_FAKE_LTM_NO_IPS") != "1":
                cname, addr = ltm_nets[target]
                print(json.dumps([{
                    "Name": target,
                    "Internal": False,
                    "Containers": {"ltm": {"Name": cname, "IPv4Address": addr}},
                }]))
                return 0
            internal = os.environ.get("GANTRY_FAKE_NETWORK_INTERNAL", "true") != "false"
            gateway = os.environ.get("GANTRY_FAKE_GATEWAY", "172.31.0.1")
            ipam = {"Config": [{"Subnet": "172.31.0.0/24"}]}
            if gateway:
                ipam["Config"][0]["Gateway"] = gateway
            containers = {}
            if os.environ.get("GANTRY_FAKE_NO_CONTAINERS") != "1":
                for idx, name in enumerate(_project_containers()):
                    containers[f"id{idx}"] = {"Name": name}
            payload = [{
                "Name": "gantry-internal",
                "Internal": internal,
                "EnableIPv6": False,
                "Options": (
                    {}
                    if os.environ.get("GANTRY_FAKE_GATEWAY_MODE") == "missing"
                    else {
                        "com.docker.network.bridge.gateway_mode_ipv4":
                            os.environ.get("GANTRY_FAKE_GATEWAY_MODE", "isolated")
                    }
                ),
                "IPAM": ipam,
                "Containers": containers,
            }]
            print(json.dumps(payload))
            return 0
        return 0
    if cmd == "inspect":
        names = [a for a in rest if not a.startswith("-")]
        if not names:
            print("[]")
            return 1
        name = names[-1].lstrip("/")
        known = set(_project_containers()) | {"shared-neo4j", "shared-rag"}
        if name not in known:
            print("[]")
            return 1
        if name in {"shared-neo4j", "shared-rag"}:
            print("[]")
            return 1
        print(json.dumps([_inspect_payload(name)]))
        return 0
    if cmd == "ps":
        if os.environ.get("GANTRY_FAKE_PS_FAIL") == "1":
            print("docker ps failed", file=sys.stderr)
            return 1
        if os.environ.get("GANTRY_FAKE_NO_CONTAINERS") == "1":
            return 0
        for name in _project_containers():
            print(name)
        return 0
    if cmd == "compose":
        if os.environ.get("GANTRY_GATE_OK") != "1" and any(
            token in rest for token in ("config", "up", "create", "start", "restart", "build")
        ):
            print("GANTRY_GATE_OK must be set", file=sys.stderr)
            return 1
        if "config" in rest:
            if "--format" in rest and "json" in rest:
                print(json.dumps(_compose_json()))
            else:
                print("services: {}")
            return 0
        return 0
    if cmd == "run":
        network = ""
        prev = ""
        for arg in rest:
            if prev == "--network":
                network = arg
            prev = arg
        if network == "none":
            if os.environ.get("GANTRY_FAKE_VOLUME_FAIL") == "1":
                print("volume missing", file=sys.stderr)
                return 1
            mount = os.environ.get("GANTRY_FAKE_VOLUME_MOUNT") or ""
            if mount:
                Path(mount).mkdir(parents=True, exist_ok=True)
            rewritten = []
            skip_next = False
            i = 0
            tokens = list(rest)
            while i < len(tokens):
                tok = tokens[i]
                if skip_next:
                    skip_next = False
                    i += 1
                    continue
                if tok in {
                    "--network", "--pull", "--user", "-u", "-v", "--volume",
                    "-e", "--env", "-w", "--workdir", "--cap-drop",
                }:
                    skip_next = True
                    i += 1
                    continue
                if tok.startswith("-"):
                    i += 1
                    continue
                rewritten = tokens[i:]
                break
            if rewritten:
                rewritten = rewritten[1:]
            mapped = []
            for arg in rewritten:
                if arg.startswith("/app/data/"):
                    arg = str(Path(mount) / arg[len("/app/data/"):])
                elif arg.startswith("/data/"):
                    arg = str(Path(mount) / arg[len("/data/"):])
                mapped.append(arg)
            os.execvp(mapped[0], mapped)
        if "--cap-drop" not in rest or "ALL" not in rest:
            print("probe missing --cap-drop ALL", file=sys.stderr)
            return 1
        probe_count_path = os.environ.get("GANTRY_FAKE_PROBE_COUNT_FILE")
        count = 0
        if probe_count_path:
            p = Path(probe_count_path)
            if p.exists():
                count = int(p.read_text() or "0")
            count += 1
            p.write_text(str(count))
        after_up = os.environ.get("GANTRY_FAKE_PROBE_REACHABLE_AFTER_UP") == "1"
        reachable = os.environ.get("GANTRY_FAKE_PROBE_REACHABLE") == "1" or (
            after_up and count >= 2
        )
        if os.environ.get("GANTRY_FAKE_PROBE_CRASH") == "1":
            print("probe crashed", file=sys.stderr)
            return 1
        targets = rest[rest.index("-c") + 2:] if "-c" in rest else []
        forced = os.environ.get("GANTRY_FAKE_PROBE_STATUS", "")
        for tok in targets:
            host = tok.rsplit(":", 1)[0]
            # Names do not resolve on an isolated network (EAI_AGAIN).
            status = (
                "dns_again"
                if host in {"shared-neo4j", "shared-rag", "host.lima.internal"}
                else "unreachable"
            )
            if reachable and tok == "shared-neo4j:7687":
                status = "open"
            if forced and "=" in forced:
                want, value = forced.split("=", 1)
                if tok == want or tok.startswith(want + ":"):
                    status = value
            print(f"RESULT {tok} {status}")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
