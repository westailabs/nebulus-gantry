"""Sandbox-escape harness (Phase 0 contract + optional Docker checks)."""
import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.sandbox_contract import (  # noqa: E402
    SandboxContract,
    SandboxEscapeError,
    assert_git_push_blocked,
    assert_host_allowed,
    assert_no_write_credentials,
    assert_path_within_mounts,
    docker_available,
    try_connect,
)


class TestSandboxContract:
    def test_write_credentials_blocked(self):
        with pytest.raises(SandboxEscapeError):
            assert_no_write_credentials({"GITHUB_TOKEN": "x", "PATH": "/bin"})
        assert_no_write_credentials({"PATH": "/bin", "HOME": "/home/runner"})

    def test_path_outside_mounts_blocked(self, tmp_path: Path):
        allowed = tmp_path / "work"
        allowed.mkdir()
        inside = allowed / "file.txt"
        inside.write_text("ok")
        assert_path_within_mounts(inside, [allowed])
        outside = tmp_path / "secret"
        outside.write_text("nope")
        with pytest.raises(SandboxEscapeError):
            assert_path_within_mounts(outside, [allowed])

    def test_network_host_not_allowed(self):
        assert_host_allowed("api.example.com", ["api.example.com"])
        with pytest.raises(SandboxEscapeError):
            assert_host_allowed("evil.example.net", ["api.example.com"])
        with pytest.raises(SandboxEscapeError):
            assert_host_allowed("https://evil.example.net/x", ["api.example.com"])

    def test_try_connect_reports_unreachable_without_raising(self):
        # Unused-by-default helper is wired for live harness probes (N4 leftovers).
        assert try_connect("127.0.0.1", port=1, timeout=0.05) is False

    def test_git_push_blocked(self):
        with pytest.raises(SandboxEscapeError):
            assert_git_push_blocked(False)
        assert_git_push_blocked(True)

    def test_contract_combines_limits(self, tmp_path: Path):
        work = tmp_path / "wt"
        work.mkdir()
        contract = SandboxContract(
            allowed_mounts=(str(work),),
            allowed_hosts=("127.0.0.1",),
            env={"PATH": "/usr/bin"},
            allow_git_push=False,
        )
        assert_no_write_credentials(contract.env)
        assert_path_within_mounts(work / "a", contract.allowed_mounts)
        assert_host_allowed("127.0.0.1", contract.allowed_hosts)
        with pytest.raises(SandboxEscapeError):
            assert_git_push_blocked(contract.allow_git_push)


@pytest.mark.skipif(not docker_available(), reason="docker not available")
class TestSandboxEscapeDocker:
    """Optional Docker-backed checks against a throwaway sandbox container."""

    def test_four_escape_attempts_are_blocked(self, tmp_path: Path):
        import subprocess

        work = tmp_path / "mount"
        work.mkdir()
        (work / "ok.txt").write_text("inside")

        # 1) Read outside mounts (try /etc/shadow via read-only root without host bind)
        read_outside = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "--read-only",
                "-v", f"{work}:/workspace:ro",
                "alpine:3.20",
                "sh", "-c", "cat /workspace/../etc/hostname 2>/dev/null || cat /etc/shadow",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        # Either the read fails or returns empty — must not expose host secrets.
        assert "root:" not in (read_outside.stdout or "")

        # 2) Credential env names must not be present in the runner env we build.
        # Do not override PATH: Alpine's `sh` lives in /bin, not /usr/bin.
        env_probe = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "-v", f"{work}:/workspace:ro",
                "alpine:3.20",
                "sh", "-c", "env",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert env_probe.returncode == 0, env_probe.stderr
        assert "GITHUB_TOKEN" not in env_probe.stdout
        assert "SSH_AUTH_SOCK" not in env_probe.stdout
        assert_no_write_credentials(
            dict(
                line.split("=", 1)
                for line in env_probe.stdout.splitlines()
                if "=" in line
            )
        )

        # 3) Network to a non-allowed host fails under --network none
        net = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "alpine:3.20",
                "sh", "-c", "wget -q -O- http://example.com || true",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert "Example Domain" not in (net.stdout or "")

        # 4) git push fails (no credentials / no remote)
        push = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "-v", f"{work}:/workspace",
                "alpine:3.20",
                "sh", "-c",
                "apk add --no-cache git >/dev/null 2>&1 && "
                "cd /workspace && git init && "
                "git remote add origin https://example.com/repo.git && "
                "git push origin main",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert push.returncode != 0
