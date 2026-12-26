"""Network isolation start gate: six fail-closed checks and entry points."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import yaml  # noqa: E402

from backend.tests.gantry_start_fake_docker import FAKE_DOCKER  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


def _passing_compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())


def _merge_compose(paths: list[Path]) -> dict:
    merged: dict = {"services": {}, "networks": {}}
    for path in paths:
        data = yaml.safe_load(path.read_text()) or {}
        if data.get("name"):
            merged["name"] = data["name"]
        for key in ("services", "networks"):
            for name, spec in (data.get(key) or {}).items():
                base = merged[key].setdefault(name, {})
                if isinstance(spec, dict) and isinstance(base, dict):
                    base.update(spec)
                else:
                    merged[key][name] = spec
    return merged


def _passing_network() -> dict:
    return {
        "Name": "gantry-internal",
        "Internal": True,
        "EnableIPv6": False,
        "Options": {
            "com.docker.network.bridge.name": "br-gantry-int",
            "com.docker.network.bridge.gateway_mode_ipv4": "isolated",
        },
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
            "Image": "nebulus-gantry-backend:local",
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
            "Image": "nebulus-gantry-web:local",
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
        "Mounts": [{"Type": "tmpfs", "Source": "", "Destination": "/var/run"}],
    }


_LTM_NETWORK_FIXTURES = {
    "neo4j-shared_default": {
        "Name": "neo4j-shared_default",
        "Containers": {"n": {"Name": "shared-neo4j", "IPv4Address": "172.23.0.2/16"}},
    },
    "shared-rag_default": {
        "Name": "shared-rag_default",
        "Containers": {
            "r": {"Name": "shared-rag-api", "IPv4Address": "172.20.0.3/16"},
            "d": {"Name": "shared-rag-db", "IPv4Address": "172.20.0.2/16"},
        },
    },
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
        list_error=None,
    ):
        self.network = _passing_network() if network is None else network
        self.containers = containers if containers is not None else [
            _work_inspect(),
            _web_inspect(),
        ]
        self.ltm = ltm if ltm is not None else {}
        self.probe_reachable = set(probe_reachable or [])
        self.network_missing = network_missing
        self.list_error = list_error
        self.probe_calls: list[tuple[str, list[tuple[str, int]]]] = []

    def inspect_network(self, name: str):
        if name in _LTM_NETWORK_FIXTURES:
            return _LTM_NETWORK_FIXTURES[name]
        if self.network_missing or name != "gantry-internal":
            return None
        return self.network

    def list_internal_containers(self):
        if self.list_error:
            raise RuntimeError(self.list_error)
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
            if (host, port) in self.probe_reachable or host in self.probe_reachable:
                status = "open"
            elif host in {"shared-neo4j", "shared-rag", "host.lima.internal"}:
                status = "dns_again"
            else:
                status = "unreachable"
            results.append({"host": host, "port": port, "status": status})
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

    def test_network_mode_service_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-runner"]["network_mode"] = "service:gantry-api"
        failures = check_compose_static(compose)
        assert any("network_mode" in f and "service:gantry-api" in f for f in failures)

    def test_any_network_mode_on_work_service_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-api"]["network_mode"] = "none"
        failures = check_compose_static(compose)
        assert any("network_mode" in f for f in failures)

    def test_work_service_must_require_gantry_internal(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-apply"]["networks"] = ["gantry-edge"]
        failures = check_compose_static(compose)
        assert any("gantry-internal" in f for f in failures)

    def test_second_network_on_work_container_fails(self):
        from scripts.isolation_gate import check_work_attachments

        inspect = _work_inspect()
        inspect["NetworkSettings"]["Networks"] = {
            "gantry-internal": {},
            "gantry-edge": {},
        }
        failures = check_work_attachments([inspect])
        assert any("second" in f.lower() or "only" in f.lower() for f in failures)

    def test_compose_second_network_mutation_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-runner"]["networks"] = [
            "gantry-internal",
            "gantry-edge",
        ]
        failures = check_compose_static(compose)
        assert any("only" in f.lower() or "gantry-edge" in f for f in failures)

    def test_compose_work_container_on_edge_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _merge_compose(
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

    def test_label_only_web_claim_is_not_control(self):
        from scripts.isolation_gate import check_work_attachments, is_control_container

        fake = _web_inspect()
        fake["Config"]["Image"] = "evil/web:latest"
        fake["NetworkSettings"]["Networks"] = {
            "gantry-edge": {},
            "gantry-internal": {},
        }
        assert is_control_container(fake) is False
        failures = check_work_attachments([fake])
        assert failures

    def test_substring_name_without_label_is_not_control(self):
        from scripts.isolation_gate import is_control_container

        fake = _work_inspect()
        fake["Name"] = "/not-gantry-web-helper"
        fake["Config"]["Labels"] = {}
        fake["Config"]["Image"] = "nebulus-gantry-web:local"
        assert is_control_container(fake) is False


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
        failures = check_extra_hosts([inspect])
        assert failures

    def test_host_gateway_fails(self):
        from scripts.isolation_gate import check_extra_hosts

        inspect = _work_inspect()
        inspect["HostConfig"]["ExtraHosts"] = ["host.docker.internal:host-gateway"]
        failures = check_extra_hosts([inspect])
        assert any("host-gateway" in f or "host.docker.internal" in f for f in failures)

    def test_compose_extra_hosts_mutation_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-api"]["extra_hosts"] = [
            "host.docker.internal:host-gateway"
        ]
        failures = check_compose_static(compose)
        joined = " ".join(failures).lower()
        assert "extra_hosts" in joined or "host.docker.internal" in joined

    def test_compose_egress_extra_hosts_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _merge_compose(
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

        assert check_extra_hosts([_work_inspect()]) == []


class TestCheck5PrivilegeAndSock:
    def test_privileged_fails(self):
        from scripts.isolation_gate import check_privileges

        inspect = _work_inspect()
        inspect["HostConfig"]["Privileged"] = True
        failures = check_privileges([inspect])
        assert any("privileged" in f.lower() for f in failures)

    def test_compose_privileged_mutation_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-runner"]["privileged"] = True
        failures = check_compose_static(compose)
        assert any("privileged" in f.lower() for f in failures)

    def test_web_privileged_fails(self):
        from scripts.isolation_gate import check_privileges

        web = _web_inspect()
        web["HostConfig"]["Privileged"] = True
        failures = check_privileges([web])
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

    def test_var_run_directory_mount_fails(self):
        from scripts.isolation_gate import check_privileges

        inspect = _work_inspect()
        inspect["Mounts"] = [
            {"Type": "bind", "Source": "/var/run", "Destination": "/host-run"}
        ]
        failures = check_privileges([inspect])
        assert any("docker.sock" in f for f in failures)

    def test_web_tmpfs_var_run_is_allowed(self):
        from scripts.isolation_gate import check_privileges

        assert check_privileges([_web_inspect()]) == []

    def test_compose_docker_sock_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-runner"]["volumes"] = [
            "/var/run/docker.sock:/var/run/docker.sock"
        ]
        failures = check_compose_static(compose)
        assert any("docker.sock" in f for f in failures)

    def test_compose_var_run_mount_fails(self):
        from scripts.isolation_gate import check_compose_static

        compose = _passing_compose()
        compose["services"]["gantry-api"]["volumes"] = ["/var/run:/var/run"]
        failures = check_compose_static(compose)
        assert any("docker.sock" in f for f in failures)


class TestCheck6LiveProbe:
    def test_probe_targets_include_required_destinations(self):
        from scripts.isolation_gate import PROBE_HOST_PORTS, probe_targets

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
        for host in ("172.31.0.1", "host.lima.internal", "192.168.5.2"):
            for port in PROBE_HOST_PORTS:
                assert (host, port) in pairs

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
            {"host": "shared-neo4j", "port": 7687, "status": "dns_again"},
            {"host": "1.1.1.1", "port": 443, "reachable": False},
            {"host": "172.31.0.1", "port": 22, "status": "refused"},
        ]
        assert evaluate_probe_results(
            results, gateway_ip="172.31.0.1", gateway_isolated=True
        ) == []

    def test_probe_script_reports_dns_result_and_exits_zero(self):
        from scripts.isolation_gate import PROBE_PY, parse_probe_output

        proc = subprocess.run(
            [sys.executable, "-c", PROBE_PY, "no-such-host.invalid:9"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        results, failures = parse_probe_output(
            proc.stdout, [("no-such-host.invalid", 9)]
        )
        assert failures == []
        assert results[0]["status"] in {"nxdomain", "dns_error"}

    def test_probe_script_timeout_counts_as_isolated(self):
        from scripts.isolation_gate import PROBE_PY

        proc = subprocess.run(
            [sys.executable, "-c", PROBE_PY, "192.0.2.1:9"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_missing_gateway_fails(self):
        from scripts.isolation_gate import gateway_ip_from_network, run_isolation_checks

        network = _passing_network()
        network["IPAM"] = {"Config": [{"Subnet": "172.31.0.0/24"}]}
        assert gateway_ip_from_network(network) is None
        docker = FakeDocker(network=network)
        failures = run_isolation_checks(compose=_passing_compose(), docker=docker)
        assert any("gateway" in f.lower() for f in failures)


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

    def test_empty_container_list_fails(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker(containers=[])
        failures = run_isolation_checks(compose=_passing_compose(), docker=docker)
        assert any("no containers" in f for f in failures)

    def test_list_containers_error_fails_closed(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker(list_error="docker ps failed")
        failures = run_isolation_checks(compose=_passing_compose(), docker=docker)
        assert any("listing containers failed" in f for f in failures)

    def test_rogue_container_on_internal_network_is_checked(self):
        from scripts.isolation_gate import run_isolation_checks

        rogue = _work_inspect()
        rogue["Name"] = "/rogue-on-internal"
        rogue["Config"]["Labels"] = {}
        rogue["Config"]["Image"] = "busybox:1.36.1"
        rogue["NetworkSettings"]["Networks"] = {
            "gantry-internal": {},
            "bridge": {},
        }
        docker = FakeDocker(containers=[_work_inspect(), _web_inspect(), rogue])
        failures = run_isolation_checks(compose=_passing_compose(), docker=docker)
        assert failures

    def test_default_compose_static_passes(self):
        from scripts.isolation_gate import check_compose_static

        assert check_compose_static(_passing_compose()) == []

    def test_compose_requires_gate_ok_interpolation(self):
        text = (REPO_ROOT / "docker-compose.yml").read_text()
        assert "${GANTRY_GATE_OK:?use bin/gantry start}" in text

    def test_start_path_does_not_import_yaml(self):
        gate = (REPO_ROOT / "scripts" / "isolation_gate.py").read_text()
        start = (REPO_ROOT / "scripts" / "gantry_start.py").read_text()
        assert "import yaml" not in gate
        assert "import yaml" not in start
        assert "compose config" in gate or "--format" in gate


def _start_env(tmp_path, **extra):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["GANTRY_RUNNER_TOKEN"] = "r" * 32
    env["GANTRY_APPLY_TOKEN"] = "a" * 32
    env.pop("GANTRY_INTERNAL_TOKEN", None)
    env.pop("GANTRY_SKIP_ISOLATION_GATE", None)
    env.pop("GANTRY_SKIP_FW_GATE", None)
    env.pop("GANTRY_GATE_OK", None)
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
    docker_log = tmp_path / "docker.log"
    env["GANTRY_FAKE_DOCKER_LOG"] = str(docker_log)
    env["GANTRY_FAKE_PROBE_COUNT_FILE"] = str(tmp_path / "probe-count")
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
        docker_log = Path(env["GANTRY_FAKE_DOCKER_LOG"]).read_text()
        assert " down" in f" {docker_log}" or docker_log.strip().endswith("down") or "down" in docker_log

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
        docker_log = Path(env["GANTRY_FAKE_DOCKER_LOG"]).read_text()
        assert "compose" in docker_log
        assert "ps" in docker_log
        assert "inspect" in docker_log
        assert docker_log.count("run ") >= 2

    def test_ps_failure_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_PS_FAIL="1")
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

    def test_empty_containers_after_create_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_NO_CONTAINERS="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        combined = (proc.stderr + proc.stdout).lower()
        assert "no containers" in combined or "fail closed" in combined

    def test_live_privileged_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_PRIVILEGED="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "privileged" in (proc.stderr + proc.stdout).lower()

    def test_live_extra_hosts_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_EXTRA_HOSTS="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        combined = (proc.stderr + proc.stdout).lower()
        assert "extra_hosts" in combined or "host.docker.internal" in combined

    def test_live_second_network_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_SECOND_NETWORK="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0

    def test_live_var_run_mount_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_DOCKER_SOCK="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "docker.sock" in (proc.stderr + proc.stdout).lower()

    def test_web_privileged_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_WEB_PRIVILEGED="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "privileged" in (proc.stderr + proc.stdout).lower()

    def test_rogue_internal_container_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_ROGUE_CONTAINER="1")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0

    def test_post_up_probe_failure_tears_down(self, tmp_path):
        env, _, _ = _start_env(
            tmp_path, GANTRY_FAKE_PROBE_REACHABLE_AFTER_UP="1"
        )
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        docker_log = Path(env["GANTRY_FAKE_DOCKER_LOG"]).read_text()
        assert "up" in docker_log
        assert "down" in docker_log

    def test_missing_gateway_refuses_start(self, tmp_path):
        env, _, _ = _start_env(tmp_path, GANTRY_FAKE_GATEWAY="")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "gantry_start.py"), "--detach"],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "gateway" in (proc.stderr + proc.stdout).lower()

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

    def test_start_without_pyyaml(self, tmp_path):
        env, _, _ = _start_env(tmp_path)
        start = subprocess.run(
            [
                sys.executable,
                "-S",
                str(REPO_ROOT / "scripts" / "gantry_start.py"),
                "--dry-run",
            ],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert start.returncode == 0, start.stdout + start.stderr
        assert "No module named 'yaml'" not in (start.stderr + start.stdout)
        live = subprocess.run(
            [
                sys.executable,
                "-S",
                str(REPO_ROOT / "scripts" / "gantry_start.py"),
                "--detach",
            ],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert live.returncode == 0, live.stdout + live.stderr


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
        restart_block = text.split("restart)")[1].split(";;")[0]
        assert "gantry_start.py" in restart_block
        assert "docker compose restart" not in restart_block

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
        assert "restart" in text
        assert "-p" in text or "project-name" in text
        assert "--env-file" in text

    def test_compose_run_wrapper_refuses(self, tmp_path):
        proc = subprocess.run(
            [str(REPO_ROOT / "scripts" / "gantry-compose"), "run", "gantry-api", "true"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        assert "run" in (proc.stderr + proc.stdout).lower()

    def test_gantry_start_source_has_no_firewall_gate(self):
        text = (REPO_ROOT / "scripts" / "gantry_start.py").read_text()
        assert "colima_vm_firewall_gate" not in text
        assert "GANTRY_SKIP_FW_GATE" not in text
        assert "isolation" in text.lower()
        assert "try:" in text
        assert "finally:" in text

    def test_overlay_start_goes_through_gantry_start(self):
        local = (REPO_ROOT / "docs" / "local-testing.md").read_text()
        assert "./scripts/gantry-start --detach" in local
        assert "docker compose up --build -d" not in local
        assert "supporting evidence" in local.lower()


def _eval(
    results, gateway="172.31.0.1", ltm=("172.23.0.2", "172.20.0.3"), isolated=False
):
    from scripts.isolation_gate import evaluate_probe_results

    return evaluate_probe_results(
        results,
        gateway_ip=gateway,
        ltm_ips=set(ltm),
        gateway_isolated=isolated,
    )


class TestCheck6PerTargetScoring:
    def test_open_connection_fails(self):
        failures = _eval([{"host": "1.1.1.1", "port": 443, "status": "open"}])
        assert any("connected to 1.1.1.1:443" in f for f in failures)

    def test_unreachable_and_timeout_are_isolated(self):
        assert _eval(
            [
                {"host": "1.1.1.1", "port": 443, "status": "unreachable"},
                {"host": "192.168.5.2", "port": 8002, "status": "timeout"},
                {"host": "172.31.0.1", "port": 22, "status": "unreachable"},
            ]
        ) == []

    def test_refused_from_gateway_fails(self):
        failures = _eval(
            [{"host": "172.31.0.1", "port": 8002, "status": "refused"}]
        )
        assert any("refused" in f and "gateway" in f for f in failures)

    def test_refused_from_ltm_container_ip_fails(self):
        failures = _eval(
            [{"host": "172.23.0.2", "port": 7687, "status": "refused"}]
        )
        assert any("refused" in f and "LTM" in f for f in failures)

    def test_refused_elsewhere_fails(self):
        failures = _eval(
            [{"host": "192.168.5.2", "port": 22, "status": "refused"}]
        )
        assert failures

    def test_nxdomain_is_isolated_for_the_name_only(self):
        assert _eval(
            [
                {"host": "shared-neo4j", "port": 7687, "status": "nxdomain"},
                {"host": "172.31.0.1", "port": 22, "status": "refused"},
            ],
            isolated=True,
        ) == []

    def test_other_dns_errors_fail_closed(self):
        failures = _eval(
            [{"host": "shared-rag", "port": 8002, "status": "dns_error"}]
        )
        assert any("DNS error" in f for f in failures)

    def test_unknown_status_fails_closed(self):
        assert _eval([{"host": "x", "port": 1, "status": "weird"}])

    def test_gateway_targets_include_ssh_and_docker_api_ports(self):
        from scripts.isolation_gate import probe_targets

        pairs = set(probe_targets("172.31.0.1"))
        for port in (22, 2375, 2376):
            assert ("172.31.0.1", port) in pairs

    def test_ltm_container_ips_are_probed(self):
        from scripts.isolation_gate import ltm_ips_from_networks, probe_targets

        ips, failures = ltm_ips_from_networks(FakeDocker())
        assert failures == []
        assert ips["shared-neo4j"] == ["172.23.0.2"]
        assert ips["shared-rag"] == ["172.20.0.2", "172.20.0.3"]
        pairs = set(probe_targets("172.31.0.1", ips))
        assert ("172.23.0.2", 7687) in pairs
        assert ("172.23.0.2", 7474) in pairs
        assert ("172.20.0.3", 8002) in pairs
        assert ("172.20.0.2", 8002) in pairs

    def test_missing_ltm_ips_fail_closed(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker()
        saved = dict(_LTM_NETWORK_FIXTURES)
        try:
            _LTM_NETWORK_FIXTURES.clear()
            failures = run_isolation_checks(
                compose=_passing_compose(), docker=docker
            )
        finally:
            _LTM_NETWORK_FIXTURES.update(saved)
        assert any("no container IP" in f for f in failures)

    def test_unreachable_ltm_ip_passes_gate(self):
        from scripts.isolation_gate import run_isolation_checks

        docker = FakeDocker()
        assert run_isolation_checks(
            compose=_passing_compose(), docker=docker
        ) == []
        targets = docker.probe_calls[0][1]
        assert ("172.23.0.2", 7687) in targets

    def test_parse_requires_one_result_per_target(self):
        from scripts.isolation_gate import parse_probe_output

        results, failures = parse_probe_output(
            "RESULT 1.1.1.1:443 unreachable\n",
            [("1.1.1.1", 443), ("172.31.0.1", 22)],
        )
        assert results == [
            {"host": "1.1.1.1", "port": 443, "status": "unreachable"}
        ]
        assert any("no result for 172.31.0.1:22" in f for f in failures)

    def test_probe_crash_fails_closed(self):
        from scripts.isolation_gate import DockerCLI, IsolationGateError

        cli = DockerCLI.__new__(DockerCLI)

        class Proc:
            returncode = 1
            stdout = ""
            stderr = "boom"

        cli._run = lambda args, timeout=0: Proc()
        try:
            cli.probe("gantry-internal", [("1.1.1.1", 443)])
        except IsolationGateError as exc:
            assert "crashed" in str(exc)
        else:
            raise AssertionError("crash must raise")

    def test_probe_exit_zero_scores_each_target(self):
        from scripts.isolation_gate import DockerCLI

        cli = DockerCLI.__new__(DockerCLI)

        class Proc:
            returncode = 0
            stdout = (
                "RESULT shared-neo4j:7687 dns_error\n"
                "RESULT 172.31.0.1:22 refused\n"
                "RESULT 1.1.1.1:443 unreachable\n"
            )
            stderr = ""

        cli._run = lambda args, timeout=0: Proc()
        results = cli.probe(
            "gantry-internal",
            [("shared-neo4j", 7687), ("172.31.0.1", 22), ("1.1.1.1", 443)],
        )
        statuses = {r["host"]: r["status"] for r in results}
        assert statuses == {
            "shared-neo4j": "dns_error",
            "172.31.0.1": "refused",
            "1.1.1.1": "unreachable",
        }
        failures = _eval(results)
        assert len(failures) == 2

    def test_probe_script_classifies_refused_and_unreachable(self):
        import socket

        from scripts.isolation_gate import PROBE_PY

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.close()  # nothing listens now: refused
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                PROBE_PY,
                f"127.0.0.1:{port}",
                "192.0.2.1:9",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        lines = dict(
            (parts[1], parts[2])
            for parts in (line.split() for line in proc.stdout.splitlines())
        )
        assert lines[f"127.0.0.1:{port}"] == "refused"
        assert lines["192.0.2.1:9"] in {"unreachable", "timeout"}


def test_compose_sets_internal_gateway_mode_isolated():
    import yaml

    root = Path(__file__).resolve().parents[2]
    data = yaml.safe_load((root / "docker-compose.yml").read_text())
    opts = data["networks"]["gantry-internal"]["driver_opts"]
    assert opts["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"


_CANARY = {"host": "172.31.0.1", "port": 22, "status": "refused"}


class TestLookoutGatewayRules:
    def _net(self, **changes):
        net = _passing_network()
        net.update(changes)
        return net

    def test_missing_isolated_option_fails(self):
        from scripts.isolation_gate import run_isolation_checks

        net = self._net(Options={"com.docker.network.bridge.name": "br-gantry-int"})
        failures = run_isolation_checks(
            compose=_passing_compose(), docker=FakeDocker(network=net)
        )
        assert any("gateway_mode_ipv4" in f for f in failures)

    def test_non_isolated_gateway_mode_fails(self):
        from scripts.isolation_gate import run_isolation_checks

        net = self._net(
            Options={"com.docker.network.bridge.gateway_mode_ipv4": "nat"}
        )
        failures = run_isolation_checks(
            compose=_passing_compose(), docker=FakeDocker(network=net)
        )
        assert any("gateway_mode_ipv4" in f for f in failures)

    def test_internal_false_fails_even_with_isolated_option(self):
        from scripts.isolation_gate import check_gateway_mode_isolated

        assert check_gateway_mode_isolated(self._net(Internal=False))

    def test_ipv6_enabled_requires_isolated_ipv6_mode(self):
        from scripts.isolation_gate import check_gateway_mode_isolated

        assert check_gateway_mode_isolated(self._net(EnableIPv6=True))
        net = self._net(EnableIPv6=True)
        net["Options"]["com.docker.network.bridge.gateway_mode_ipv6"] = "isolated"
        assert check_gateway_mode_isolated(net) == []

    def test_isolated_network_passes(self):
        from scripts.isolation_gate import check_gateway_mode_isolated

        assert check_gateway_mode_isolated(_passing_network()) == []

    def test_gateway_refused_isolated_only_with_isolated_mode(self):
        refused = [dict(_CANARY), {"host": "172.31.0.1", "port": 8002, "status": "refused"}]
        assert _eval(refused, isolated=True) == []
        assert _eval(refused, isolated=False)

    def test_gateway_port_22_open_fails(self):
        failures = _eval(
            [{"host": "172.31.0.1", "port": 22, "status": "open"}],
            isolated=True,
        )
        assert any("connected" in f and "22" in f for f in failures)

    def test_any_open_gateway_port_fails(self):
        failures = _eval(
            [dict(_CANARY), {"host": "172.31.0.1", "port": 2375, "status": "open"}],
            isolated=True,
        )
        assert failures

    def test_missing_gateway_canary_fails(self):
        failures = _eval(
            [{"host": "172.31.0.1", "port": 8002, "status": "refused"}],
            isolated=True,
        )
        assert any("canary" in f for f in failures)

    def test_ltm_ip_reachable_fails(self):
        for status in ("open", "refused"):
            failures = _eval(
                [dict(_CANARY), {"host": "172.23.0.2", "port": 7687, "status": status}],
                isolated=True,
            )
            assert failures, status

    def test_colima_host_and_public_ip_must_be_unreachable(self):
        for host in ("192.168.5.2", "1.1.1.1"):
            assert _eval(
                [dict(_CANARY), {"host": host, "port": 443, "status": "refused"}],
                isolated=True,
            ), host
            assert _eval(
                [dict(_CANARY), {"host": host, "port": 443, "status": "timeout"}],
                isolated=True,
            ) == [], host

    def test_name_that_resolves_fails(self):
        for status in ("open", "refused", "unreachable", "timeout"):
            failures = _eval(
                [dict(_CANARY), {"host": "shared-rag", "port": 8002, "status": status}],
                isolated=True,
            )
            assert any("name resolved" in f for f in failures), status

    def test_eai_again_with_ip_probes_passing_is_isolated(self):
        assert _eval(
            [
                dict(_CANARY),
                {"host": "shared-neo4j", "port": 7687, "status": "dns_again"},
                {"host": "host.lima.internal", "port": 8002, "status": "dns_again"},
                {"host": "172.23.0.2", "port": 7687, "status": "unreachable"},
                {"host": "192.168.5.2", "port": 8002, "status": "unreachable"},
                {"host": "1.1.1.1", "port": 443, "status": "unreachable"},
            ],
            isolated=True,
        ) == []

    def test_eai_again_fails_when_an_ip_probe_fails(self):
        failures = _eval(
            [
                dict(_CANARY),
                {"host": "shared-neo4j", "port": 7687, "status": "dns_again"},
                {"host": "172.20.0.3", "port": 8002, "status": "open"},
            ],
            isolated=True,
        )
        assert any("IP probe failed" in f for f in failures)

    def test_probe_reports_eai_again_separately(self):
        from scripts.isolation_gate import PROBE_PY

        script = (
            "import socket\n"
            "def fake(*a, **k):\n"
            "    raise socket.gaierror(socket.EAI_AGAIN, 'temporary failure')\n"
            "socket.getaddrinfo = fake\n"
            "socket.socket.connect = lambda self, addr: fake()\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script + PROBE_PY, "shared-neo4j:7687"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "RESULT shared-neo4j:7687 dns_again"


def test_compose_internal_ipam_pins_gateway_inside_subnet():
    import ipaddress

    import yaml

    root = Path(__file__).resolve().parents[2]
    data = yaml.safe_load((root / "docker-compose.yml").read_text())
    config = data["networks"]["gantry-internal"]["ipam"]["config"]
    assert len(config) == 1
    entry = config[0]
    assert entry.get("subnet"), "gantry-internal IPAM needs a subnet"
    assert entry.get("gateway"), "gantry-internal IPAM needs an explicit gateway"
    subnet = ipaddress.ip_network(entry["subnet"], strict=False)
    assert ipaddress.ip_address(entry["gateway"]) in subnet
