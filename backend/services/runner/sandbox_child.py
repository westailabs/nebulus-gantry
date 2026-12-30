"""Child entry for the local-agent command sandbox.

Invoked as ``python -m backend.services.runner.sandbox_child``. Sets up a
user/mount/net/pid namespace jail, then supervises the allowlisted command.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import resource
import signal
import sys
import time
from pathlib import Path

CLONE_NEWNS = 0x00020000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000
CLONE_NEWUSER = 0x10000000
MS_BIND = 4096
MS_REC = 16384
MS_PRIVATE = 1 << 18
MS_RDONLY = 1
PR_SET_NO_NEW_PRIVS = 38
PR_CAPBSET_DROP = 24
_LINUX_CAPABILITY_VERSION_3 = 0x20080522
_DROP_CAPS = (1, 6, 7, 12, 16, 17, 18, 19, 21, 27)  # include SYS_CHROOT, SYS_ADMIN, NET_ADMIN

_LIBC = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)


class _CapHeader(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class _CapData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]


def _die(message: str, code: int = 125) -> None:
    sys.stderr.write(message + "\n")
    raise SystemExit(code)


def _unshare(flags: int) -> None:
    if _LIBC.unshare(flags) != 0:
        err = ctypes.get_errno()
        _die(f"unshare failed: {os.strerror(err)}")


def _mount(source: str | None, target: str, fstype: str | None, flags: int) -> None:
    src = None if source is None else source.encode()
    fs = None if fstype is None else fstype.encode()
    if _LIBC.mount(src, target.encode(), fs, ctypes.c_ulong(flags), None) != 0:
        err = ctypes.get_errno()
        _die(f"mount {target} failed: {os.strerror(err)}")


def _write_proc(path: str, value: str) -> None:
    fd = os.open(path, os.O_WRONLY)
    try:
        os.write(fd, value.encode())
    finally:
        os.close(fd)


def _bind_ro(source: str, target: str) -> None:
    if not os.path.exists(source):
        return
    os.makedirs(target, exist_ok=True)
    _mount(source, target, None, MS_BIND | MS_REC)
    _mount(source, target, None, MS_BIND | MS_REC | MS_RDONLY)


def _bind_dev(jail: str, name: str) -> None:
    source = f"/dev/{name}"
    target = os.path.join(jail, "dev", name)
    if not os.path.exists(source):
        return
    Path(target).touch()
    _mount(source, target, None, MS_BIND)


def _drop_caps() -> None:
    if _LIBC.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        _die("could not set no_new_privs")
    for cap in _DROP_CAPS:
        _LIBC.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0)
    header = _CapHeader(_LINUX_CAPABILITY_VERSION_3, 0)
    data = (_CapData * 2)()
    if _LIBC.capget(ctypes.byref(header), ctypes.byref(data)) != 0:
        _die("capget failed")
    for cap in _DROP_CAPS:
        index, bit = divmod(cap, 32)
        mask = ctypes.c_uint32(~(1 << bit) & 0xFFFFFFFF).value
        data[index].effective &= mask
        data[index].permitted &= mask
        data[index].inheritable &= mask
    if _LIBC.capset(ctypes.byref(header), ctypes.byref(data)) != 0:
        _die("capset failed")


def _apply_rlimits(cpu: int, memory: int, output: int) -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_FSIZE, (output, output))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))


def _pid_count() -> int:
    try:
        return sum(1 for name in os.listdir("/proc") if name.isdigit())
    except OSError:
        return 1


def _supervise(argv: list[str], timeout: float, pids: int) -> int:
    child = os.fork()
    if child == 0:
        os.execv(argv[0], argv)
    deadline = time.monotonic() + timeout
    while True:
        waited, status = os.waitpid(child, os.WNOHANG)
        if waited == child:
            if os.WIFEXITED(status):
                return os.WEXITSTATUS(status)
            if os.WIFSIGNALED(status):
                return 128 + os.WTERMSIG(status)
            return 1
        if _pid_count() > pids:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
            _die("sandbox pid cap exceeded", 126)
        if time.monotonic() >= deadline:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
            _die("sandbox command timed out", 124)
        time.sleep(0.05)


def _setup_jail(workspace: str) -> None:
    host_uid = os.getuid()
    host_gid = os.getgid()
    _unshare(CLONE_NEWUSER)
    try:
        _write_proc("/proc/self/setgroups", "deny")
    except OSError:
        pass
    _write_proc("/proc/self/uid_map", f"0 {host_uid} 1\n")
    _write_proc("/proc/self/gid_map", f"0 {host_gid} 1\n")
    _unshare(CLONE_NEWNS | CLONE_NEWNET | CLONE_NEWPID)
    pid = os.fork()
    if pid != 0:
        _, status = os.waitpid(pid, 0)
        if os.WIFEXITED(status):
            raise SystemExit(os.WEXITSTATUS(status))
        raise SystemExit(1)
    _mount(None, "/", None, MS_REC | MS_PRIVATE)
    jail = os.path.join("/tmp", f"gantry-jail-{os.getpid()}")
    os.makedirs(jail, exist_ok=True)
    for name in ("workspace", "usr", "lib", "lib64", "bin", "sbin", "proc", "dev", "tmp", "opt", "etc"):
        os.makedirs(os.path.join(jail, name), exist_ok=True)
    _mount(workspace, os.path.join(jail, "workspace"), None, MS_BIND)
    for source in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/opt"):
        _bind_ro(source, os.path.join(jail, source.lstrip("/")))
    exe = Path(sys.executable).resolve()
    for parent in {exe.parent, exe.parent.parent}:
        target = os.path.join(jail, str(parent).lstrip("/"))
        if str(parent) not in {"/", "/usr", "/opt"} and parent.exists():
            os.makedirs(target, exist_ok=True)
            _bind_ro(str(parent), target)
    for name in ("null", "zero", "urandom", "random"):
        _bind_dev(jail, name)
    os.chroot(jail)
    os.chdir("/workspace")
    _mount("proc", "/proc", "proc", 0)
    os.makedirs("/tmp", exist_ok=True)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 8 or args[0] != "--workspace":
        _die("sandbox_child requires --workspace PATH --timeout N --cpu N --memory N --pids N --output N -- argv")
    workspace = args[1]
    try:
        timeout = float(args[3])
        cpu = int(args[5])
        memory = int(args[7])
        pids = int(args[9])
        output = int(args[11])
    except (IndexError, ValueError):
        _die("sandbox_child limits are invalid")
    if args[2] != "--timeout" or args[4] != "--cpu" or args[6] != "--memory":
        _die("sandbox_child flags are invalid")
    if args[8] != "--pids" or args[10] != "--output" or args[12] != "--":
        _die("sandbox_child flags are invalid")
    command = args[13:]
    if not command:
        _die("sandbox_child requires a command")
    if not os.path.isdir(workspace):
        _die("sandbox workspace is missing")
    _setup_jail(workspace)
    _drop_caps()
    _apply_rlimits(max(1, cpu), max(16 * 1024 * 1024, memory), max(1024, output))
    os.environ.clear()
    os.environ.update(
        {
            "PATH": "/opt/venv/bin:/usr/bin:/bin",
            "HOME": "/workspace",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": "/workspace",
        }
    )
    return _supervise(command, max(0.1, timeout), max(2, pids))


if __name__ == "__main__":
    raise SystemExit(main())
