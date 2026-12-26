"""Network isolation start gate: six fail-closed checks and entry points."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import yaml  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


def _passing_compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())


def _passing_network() -> dict:
    return {
        "Name": "gantry-internal",
        "Internal": True,
        "IPAM": {"Config": [{"Subnet": "172.31.0.0/24", "Gateway": "172.31.0.1"}]},
        "Containers": {
            "aaa": {"Name": "nebulus-gantry-gantry-api-1"},
            "bbb": {"Name": "nebulus-gantry-gantry-web-1"},
        },
    }


def _work_inspect(**overrides) -> dict:
    data = {
        "Name": "/nebulus-gantry-gantry-runner-1",
        "Config": {
            "Labels": {"com.docker.compose.service": "gantry-runner"},
            "User": "10001:10001",
        },
        "HostConfig": {
            "NetworkMode": "gantry-internal",
            "Privileged": False,
            "CapAdd": None,
            "ExtraHosts": None,
            "Binds": [],
        },
        "NetworkSettings": {"Networks": {"gantry-internal": {}}},
        "Mounts": [],
    }
    data.update(overrides)
    return data


def _web_inspect() -> dict:
    return {
        "Name": "/nebulus-gantry-gantry-web-1",
        "Config": {
            "Labels": {"com.docker.compose.service": "gantry-web"},
        },
        "HostConfig": {
            "NetworkMode": "gantry-edge",
            "Privileged": False,
            "CapAdd": None,
            "ExtraHosts": None,
            "Binds": [],
        },
        "NetworkSettings": {
            "Networks": {"gantry-edge": {}, "gantry-internal": {}},
        },
        "Mounts": [],
    }


class FakeDocker:
    """Stubbed docker inspect / probe surface for unit tests."""

    def __init__(
        self,
        *,
        network=None,
        containers=None,
        ltm=None,
        probe_reachable=None,
        network_missing=False,
    ):
        self.network = _passing_network() if network is None else network
        self.containers = containers if containers is not None else [
            _work_inspect(),
            _web_inspect(),
        ]
        self.ltm = ltm if ltm is not None else {}
        self.probe_reachable = set(probe_reachable or [])
        self.network_missing = network_missing
        self.probe_calls: list[tuple[str, list[tuple[str, int]]]] = []

    def inspect_network(self, name: str):
        if self.network_missing or name != "gantry-internal":
            return None
        return self.network

    def list_gantry_containers(self):
        return list(self.containers)

    def inspect_container(self, name: str):
        key = name.lstrip("/")
        if key in self.ltm:
            return self.ltm[key]
        for item in self.containers:
            if item.get("Name", "").lstrip("/") == key:
                return item
        return None

    def probe(self, network: str, targets: list[tuple[str, int]]):
        self.probe_calls.append((network, list(targets)))
        results = []
        for host, port in targets:
            results.append(
                {
                    "host": host,
                    "port": port,
                    "reachable": (host, port) in self.probe_reachable
                    or host in self.probe_reachable,
                }
            )
        return results


class TestCheck1InternalNetwork:
    def test_compose_internal_false_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["networks"]["gantry-internal"]["internal"] = False
        failures = check_compose_static(compose)
        assert any("Internal" in f or "internal" in f for f in failures)

    def test_live_inspect_internal_false_fails(self):
        from scripts.isolation_gate import check_network_internal

        network = _passing_network()
        network["Internal"] = False
        failures = check_network_internal(network)
        assert failures
        assert any("Internal" in f for f in failures)

    def test_live_inspect_internal_true_passes(self):
        from scripts.isolation_gate import check_network_internal

        assert check_network_internal(_passing_network()) == []


class TestCheck2WorkContainerNetworks:
    def test_network_mode_host_fails(self):
        from scripts.isolation_gate import check_work_attachments

        inspect = _work_inspect()
        inspect["HostConfig"]["NetworkMode"] = "host"
        failures = check_work_attachments([inspect, _web_inspect()])
        assert any("host" in f.lower() or "network_mode" in f.lower() for f in failures)

    def test_network_mode_bridge_fails(self):
        from scripts.isolation_gate import check_work_attachments

        inspect = _work_inspect()
        inspect["HostConfig"]["NetworkMode"] = "bridge"
        failures = check_work_attachments([inspect])
        assert failures

    def test_network_mode_container_fails(self):
        from scripts.isolation_gate import check_work_attachments

        inspect = _work_inspect()
        inspect["HostConfig"]["NetworkMode"] = "container:abc"
        failures = check_work_attachments([inspect])
        assert failures

    def test_second_network_on_work_container_fails(self):
        from scripts.isolation_gate import check_work_attachments

        inspect = _work_inspect()
        inspect["NetworkSettings"]["Networks"] = {
            "gantry-internal": {},
            "gantry-edge": {},
        }
        failures = check_work_attachments([inspect])
        assert any("second" in f.lower() or "only" in f.lower() for f in failures)

    def test_compose_work_container_on_edge_fails(self):
        from scripts.isolation_gate import check_compose_static, merge_compose_files

        compose = merge_compose_files(
            [
                REPO_ROOT / "docker-compose.yml",
                REPO_ROOT / "docker-compose.egress.yml",
            ]
        )
        failures = check_compose_static(compose)
        assert failures

    def test_control_web_may_bridge_two_networks(self):
        from scripts.isolation_gate import check_work_attachments

        assert check_work_attachments([_work_inspect(), _web_inspect()]) == []


class TestCheck3LtmSeparation:
    def test_shared_neo4j_on_work_network_fails(self):
        from scripts.isolation_gate import check_ltm_separation

        network = _passing_network()
        network["Containers"]["ccc"] = {"Name": "shared-neo4j"}
        failures = check_ltm_separation(
            network,
            gantry_containers=[_work_inspect(), _web_inspect()],
            ltm_containers={},
        )
        assert any("shared-neo4j" in f for f in failures)

    def test_shared_rag_on_work_network_fails(self):
        from scripts.isolation_gate import check_ltm_separation

        network = _passing_network()
        network["Containers"]["ccc"] = {"Name": "shared-rag"}
        failures = check_ltm_separation(
            network,
            gantry_containers=[_work_inspect()],
            ltm_containers={},
        )
        assert any("shared-rag" in f for f in failures)

    def test_gantry_container_on_ltm_network_fails(self):
        from scripts.isolation_gate import check_ltm_separation

        runner = _work_inspect()
        runner["NetworkSettings"]["Networks"]["neo4j-shared_default"] = {}
        failures = check_ltm_separation(
            _passing_network(),
            gantry_containers=[runner],
            ltm_containers={},
        )
        assert any("neo4j-shared_default" in f or "LTM" in f for f in failures)

    def test_gantry_on_shared_rag_network_fails(self):
        from scripts.isolation_gate import check_ltm_separation

        runner = _work_inspect()
        runner["NetworkSettings"]["Networks"]["shared-rag_default"] = {}
        failures = check_ltm_separation(
            _passing_network(),
            gantry_containers=[runner],
            ltm_containers={},
        )
        assert failures

    def test_work_container_must_not_bridge_ltm(self):
        from scripts.isolation_gate import check_ltm_separation

        api = _work_inspect()
        api["Config"]["Labels"]["com.docker.compose.service"] = "gantry-api"
        api["Name"] = "/nebulus-gantry-gantry-api-1"
        api["NetworkSettings"]["Networks"] = {
            "gantry-internal": {},
            "shared-rag_default": {},
        }
        failures = check_ltm_separation(
            _passing_network(),
            gantry_containers=[api, _web_inspect()],
            ltm_containers={},
        )
        assert failures


class TestCheck4ExtraHosts:
    def test_extra_hosts_entry_fails(self):
        from scripts.isolation_gate import check_extra_hosts

        inspect = _work_inspect()
        inspect["HostConfig"]["ExtraHosts"] = ["example.internal:10.0.0.1"]
        failures = check_extra_hosts([inspect], compose=_passing_compose())
        assert failures

    def test_host_gateway_fails(self):
        from scripts.isolation_gate import check_extra_hosts

        inspect = _work_inspect()
        inspect["HostConfig"]["ExtraHosts"] = ["host.docker.internal:host-gateway"]
        failures = check_extra_hosts([inspect], compose=_passing_compose())
        assert any("host-gateway" in f or "host.docker.internal" in f for f in failures)

    def test_compose_egress_extra_hosts_fails(self):
        from scripts.isolation_gate import check_compose_static, merge_compose_files

        compose = merge_compose_files(
            [
                REPO_ROOT / "docker-compose.yml",
                REPO_ROOT / "docker-compose.egress.yml",
            ]
        )
        failures = check_compose_static(compose)
        joined = " ".join(failures).lower()
        assert "extra_hosts" in joined or "host.docker.internal" in joined

    def test_default_compose_has_no_extra_hosts(self):
        from scripts.isolation_gate import check_extra_hosts

        assert check_extra_hosts([_work_inspect()], compose=_passing_compose()) == []


class TestCheck5PrivilegeAndSock:
    def test_privileged_fails(self):
        from scripts.isolation_gate import check_privileges

        inspect = _work_inspect()
        inspect["HostConfig"]["Privileged"] = True
        failures = check_privileges([inspect])
        assert any("privileged" in f.lower() for f in failures)

    def test_net_admin_fails(self):
        from scripts.isolation_gate import check_privileges

        inspect = _work_inspect()
        inspect["HostConfig"]["CapAdd"] = ["NET_ADMIN"]
        failures = check_privileges([inspect])
        assert any("NET_ADMIN" in f for f in failures)

    def test_net_raw_fails(self):
        from scripts.isolation_gate import check_privileges

        inspect = _work_inspect()
        inspect["HostConfig"]["CapAdd"] = ["NET_RAW"]
        failures = check_privileges([inspect])
        assert any("NET_RAW" in f for f in failures)

    def test_docker_sock_mount_fails(self):
        from scripts.isolation_gate import check_privileges

        inspect = _work_inspect()
        inspect["Mounts"] = [
            {"Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}
        ]
        failures = check_privileges([inspect])
        assert any("docker.sock" in f for f in failures)

    def test_compose_docker_sock_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-runner"]["volumes"] = [
            "/var/run/docker.sock:/var/run/docker.sock"
        ]
        failures = check_compose_static(compose)
        assert any("docker.sock" in f for f in failures)


class TestCheck6LiveProbe:
    def test_probe_targets_include_required_destinations(self):
        from scripts.isolation_gate import probe_targets

        targets = probe_targets(gateway_ip="172.31.0.1")
        pairs = {(h, p) for h, p in targets}
        hosts = {h for h, _ in targets}
        assert ("shared-neo4j", 7687) in pairs
        assert ("shared-neo4j", 7474) in pairs
        assert ("shared-rag", 8002) in pairs
        assert "172.31.0.1" in hosts
        assert "host.lima.internal" in hosts
        assert "192.168.5.2" in hosts
        assert "1.1.1.1" in hosts

    def test_successful_connection_fails_gate(self):
        from scripts.isolation_gate import evaluate_probe_results

        failures = evaluate_probe_results(
            [{"host": "shared-neo4j", "port": 7687, "reachable": True}]
        )
        assert failures
        assert any("shared-neo4j" in f for f in failures)

    def test_all_failed_connections_pass(self):
        from scripts.isolation_gate import evaluate_probe_results

        results = [
            {"host": "shared-neo4j", "port": 7687, "reachable": False},
            {"host": "1.1.1.1", "port": 443, "reachable": False},
        ]
        assert evaluate_probe_results(results) == []

    def test_connection_refused_counts_as_reachable(self):
        from scripts.isolation_gate import classify_connect_error
        import errno
        import socket

        refused = ConnectionRefusedError(errno.ECONNREFUSED, "refused")
        assert classify_connect_error(refused) is True
        timeout = socket.timeout("timed out")
        assert classify_connect_error(timeout) is False
        unreachable = OSError(errno.ENETUNREACH, "unreachable")
        assert classify_connect_error(unreachable) is False


class TestRunGateWithStubs:
    def test_passing_stubs_allow_start(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker()
        failures = run_isolation_checks(
            compose=_passing_compose(),
            docker=docker,
        )
        assert failures == []
        assert docker.probe_calls
        network, targets = docker.probe_calls[0]
        assert network == "gantry-internal"
        hosts = {h for h, _ in targets}
        assert "shared-neo4j" in hosts
        assert "1.1.1.1" in hosts

    def test_missing_network_fails(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker(network_missing=True)
        failures = run_isolation_checks(compose=_passing_compose(), docker=docker)
        assert failures

    def test_probe_success_refuses(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker(probe_reachable={("shared-rag", 8002)})
        failures = run_isolation_checks(compose=_passing_compose(), docker=docker)
        assert any("shared-rag" in f for f in failures)

    def test_default_compose_static_passes(self):
        from scripts.isolation_gate import check_compose_static

        assert check_compose_static(_passing_compose()) == []


FAKE_DOCKER = r'''#!/bin/sh
cmd="$1"
shift
if [ "$cmd" = "volume" ]; then
  mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
  echo "$GANTRY_DATA_VOLUME"
  exit 0
fi
if [ "$cmd" = "network" ]; then
  sub="$1"
  shift
  if [ "$sub" = "inspect" ]; then
    if [ "${GANTRY_FAKE_NETWORK_INTERNAL:-true}" = "false" ]; then
      echo '[{"Name":"gantry-internal","Internal":false,"IPAM":{"Config":[{"Gateway":"172.31.0.1"}]},"Containers":{}}]'
    else
      echo '[{"Name":"gantry-internal","Internal":true,"IPAM":{"Config":[{"Gateway":"172.31.0.1"}]},"Containers":{}}]'
    fi
    exit 0
  fi
  exit 0
fi
if [ "$cmd" = "inspect" ]; then
  echo '[]'
  exit 1
fi
if [ "$cmd" = "ps" ]; then
  exit 0
fi
if [ "$cmd" = "compose" ]; then
  exit 0
fi
if [ "$cmd" = "run" ]; then
  network=""
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "--network" ]; then network="$arg"; fi
    prev="$arg"
  done
  if [ "$network" = "none" ]; then
    if [ "${GANTRY_FAKE_VOLUME_FAIL:-}" = "1" ]; then
      echo "volume missing" >&2
      exit 1
    fi
    mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --rm) shift ;;
        --network|--pull|--user|-u|-v|--volume|-e|--env|-w|--workdir) shift; shift ;;
        --network=*|--pull=*|--user=*|--volume=*|-v=*|-e=*|-w=*) shift ;;
        -*) shift ;;
        *) break ;;
      esac
    done
    if [ "$#" -gt 0 ]; then shift; fi
    rewritten=""
    for arg in "$@"; do
      case "$arg" in
        /app/data/*) arg="$GANTRY_FAKE_VOLUME_MOUNT/${arg#/app/data/}" ;;
      esac
      set -- "$@" "$arg"
      shift
    done
    exec "$@"
  fi
  if [ "${GANTRY_FAKE_PROBE_REACHABLE:-}" = "1" ]; then
    echo "reachable shared-neo4j:7687"
    exit 1
  fi
  exit 0
fi
exit 0
'''


def _start_env(tmp_path, **extra):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["GANTRY_RUNNER_TOKEN"] = "r" * 32
    env["GANTRY_APPLY_TOKEN"] = "a" * 32
    env.pop("GANTRY_INTERNAL_TOKEN", None)
    env.pop("GANTRY_SKIP_ISOLATION_GATE", None)
    env.pop("GANTRY_SKIP_FW_GATE", None)
    fake_docker = tmp_path / "docker"
    fake_docker.write_text(FAKE_DOCKER)
    fake_docker.chmod(0o755)
    volume = tmp_path / "gantry-data-volume"
    volume.mkdir()
    env["PATH"] = f"{tmp_path}{os.pathsep}" + env.get("PATH", "")
    env["GANTRY_DATA_VOLUME"] = "gantry-data"
    env["GANTRY_FAKE_VOLUME_MOUNT"] = str(volume)
    log_path = tmp_path / "gantry-start.log"
    env["GANTRY_START_LOG"] = str(log_path)
    env.update(extra)
    return env, volume, log_path


class TestStartRefusesOnFailedChecks:
    def test_internal_false_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_NETWORK_INTERNAL="false")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        combined = (proc.stderr + proc.stdout).lower()
        assert "internal" in combined
        assert "fail closed" in combined or "refusing" in combined

    def test_probe_reachable_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_PROBE_REACHABLE="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        combined = (proc.stderr + proc.stdout).lower()
        assert "fail closed" in combined or "refusing" in combined

    def test_passing_stub_starts(self, tmp_path):
        env, _, _ = _start_env(tmp_path)
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_egress_overlay_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path)
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "gantry_start.py"),
                "--detach",
                "-f",
                "docker-compose.yml",
                "-f",
                "docker-compose.egress.yml",
            ],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        combined = (proc.stderr + proc.stdout).lower()
        assert "fail closed" in combined or "refusing" in combined


class TestSkipPath:
    def test_skip_exact_1_warns_logs_and_audits(self, tmp_path):
        env, volume, log_path = _start_env(
            tmp_path, GANTRY_SKIP_ISOLATION_GATE="1"
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        log_text = log_path.read_text(encoding="utf-8")
        assert "WARNING" in log_text
        assert "GANTRY_SKIP_ISOLATION_GATE" in log_text
        import sqlite3

        conn = sqlite3.connect(str(volume / "gantry.db"))
        rows = conn.execute("SELECT action FROM audit_events").fetchall()
        conn.close()
        assert any("skip" in (action or "") for (action,) in rows)

    def test_skip_true_does_not_bypass(self, tmp_path):
        env, _, _ = _start_env(
            tmp_path,
            GANTRY_SKIP_ISOLATION_GATE="true",
            GANTRY_FAKE_NETWORK_INTERNAL="false",
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0


class TestEntryPoints:
    def test_bin_gantry_start_uses_gantry_start_py(self):
        text = (REPO_ROOT / "bin" / "gantry").read_text()
        start_block = text.split("start)")[1].split(";;")[0]
        assert "gantry_start.py" in start_block or "gantry-start" in start_block
        rebuild_block = text.split("rebuild)")[1].split(";;")[0]
        assert "gantry_start.py" in rebuild_block or "gantry-start" in rebuild_block

    def test_make_start_uses_gantry_start_py(self):
        text = (REPO_ROOT / "Makefile").read_text()
        assert "scripts/gantry_start.py" in text

    def test_gantry_start_wrapper_execs_python_gate(self):
        text = (REPO_ROOT / "scripts" / "gantry-start").read_text()
        assert "gantry_start.py" in text

    def test_compose_up_wrapper_runs_gate(self):
        wrapper = REPO_ROOT / "scripts" / "gantry-compose"
        assert wrapper.is_file()
        text = wrapper.read_text()
        assert "isolation" in text.lower() or "gantry_start" in text or "gantry-start" in text

    def test_gantry_start_source_has_no_firewall_gate(self):
        text = (REPO_ROOT / "scripts" / "gantry_start.py").read_text()
        assert "colima_vm_firewall_gate" not in text
        assert "GANTRY_SKIP_FW_GATE" not in text
        assert "isolation" in text.lower()

    def test_overlay_start_goes_through_gantry_start(self):
        local = (REPO_ROOT / "docs" / "local-testing.md").read_text()
        assert "./scripts/gantry-start --detach" in local
        assert "docker compose up --build -d" not in local
