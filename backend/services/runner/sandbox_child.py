"""Child entry for the local-agent command sandbox.

Invoked as ``python -m backend.services.runner.sandbox_child``. Sets up a
user/mount/net/pid namespace jail, then supervises the allowlisted command.
Every capability set is dropped after the jail is built.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import resource
import signal
import subprocess
import sys
import time
from pathlib import Path

CLONE_NEWNS = 0x00020000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000
CLONE_NEWUSER = 0x10000000
MS_RDONLY = 1
MS_NOSUID = 2
MS_NODEV = 4
MS_NOEXEC = 8
MS_REMOUNT = 32
MS_BIND = 4096
MS_REC = 16384
MS_PRIVATE = 1 << 18
MNT_DETACH = 2
PR_SET_DUMPABLE = 4
PR_SET_NO_NEW_PRIVS = 38
PR_CAPBSET_DROP = 24
PR_CAP_AMBIENT = 47
PR_CAP_AMBIENT_CLEAR_ALL = 4
_LINUX_CAPABILITY_VERSION_3 = 0x20080522

_LIBC = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_LIBC.pivot_root.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
_LIBC.pivot_root.restype = ctypes.c_int
_LIBC.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
_LIBC.umount2.restype = ctypes.c_int
_LIBC.mount.argtypes = [
    ctypes.c_char_p,
    ctypes.c_char_p,
    ctypes.c_char_p,
    ctypes.c_ulong,
    ctypes.c_char_p,
]
_LIBC.mount.restype = ctypes.c_int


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


def _mount(
    source: str | None,
    target: str,
    fstype: str | None,
    flags: int,
    data: str | None = None,
) -> None:
    src = None if source is None else source.encode()
    fs = None if fstype is None else fstype.encode()
    opts = None if data is None else data.encode()
    if _LIBC.mount(src, target.encode(), fs, ctypes.c_ulong(flags), opts) != 0:
        err = ctypes.get_errno()
        _die(f"mount {target} failed: {os.strerror(err)}")


def _write_proc(path: str, value: str) -> None:
    fd = os.open(path, os.O_WRONLY)
    try:
        os.write(fd, value.encode())
    finally:
        os.close(fd)


def _bind_ro(source: str, target: str, *, readonly: bool = True) -> None:
    if not os.path.exists(source):
        return
    if os.path.isdir(source):
        os.makedirs(target, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        Path(target).touch()
    _mount(source, target, None, MS_BIND | MS_REC)
    if readonly:
        _mount(
            None,
            target,
            None,
            MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV,
        )


def _bind_dev(jail: str, name: str) -> None:
    source = f"/dev/{name}"
    target = os.path.join(jail, "dev", name)
    if not os.path.exists(source):
        return
    Path(target).touch()
    _mount(source, target, None, MS_BIND)


def _cap_last() -> int:
    try:
        return int(Path("/proc/sys/kernel/cap_last_cap").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 40


def _drop_caps() -> None:
    """Drop bounding, effective, permitted, inheritable, and ambient caps."""
    if _LIBC.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        _die("could not set no_new_privs")
    for cap in range(0, _cap_last() + 1):
        if _LIBC.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) != 0:
            _die(f"could not drop bounding capability {cap}")
    _LIBC.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
    header = _CapHeader(_LINUX_CAPABILITY_VERSION_3, 0)
    data = (_CapData * 2)()
    if _LIBC.capset(ctypes.byref(header), ctypes.byref(data)) != 0:
        _die("capset failed")


def _apply_rlimits(cpu: int, memory: int, output: int, nproc: int) -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_FSIZE, (output, output))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))


def _pid_count() -> int:
    try:
        return sum(1 for name in os.listdir("/proc") if name.isdigit())
    except OSError:
        return 1


def _close_extra_fds() -> None:
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        names = [str(fd) for fd in range(3, 64)]
    for name in names:
        if not name.isdigit():
            continue
        fd = int(name)
        if fd <= 2:
            continue
        try:
            os.close(fd)
        except OSError:
            pass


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


_SYSTEM_ROOTS = ("/", "/usr", "/opt", "/bin", "/lib", "/lib64", "/sbin")


def _under_system_root(path: str) -> bool:
    return any(path == root or path.startswith(root + "/") for root in _SYSTEM_ROOTS if root != "/")


def _forbidden_home_bind(path: str, home: str, ancestors: list[str]) -> bool:
    real = os.path.realpath(path) if os.path.lexists(path) else os.path.normpath(path)
    if real == home or real in ancestors:
        return True
    return home.startswith(real.rstrip("/") + "/")


def _resolve_links(path: str) -> tuple[list[tuple[str, str]], str]:
    """Follow every symlink component. Return (link, target) pairs and the real path."""
    pending = list(Path(os.path.abspath(path)).parts[1:])
    current = "/"
    links: list[tuple[str, str]] = []
    hops = 0
    while pending:
        nxt = os.path.join(current, pending.pop(0))
        if os.path.islink(nxt):
            hops += 1
            if hops > 40:
                _die("sandbox interpreter symlink chain is too long")
            target = os.readlink(nxt)
            links.append((nxt, target))
            joined = target if os.path.isabs(target) else os.path.join(current, target)
            current = "/"
            pending = list(Path(os.path.normpath(joined)).parts[1:]) + pending
            continue
        current = nxt
    return links, current


def _interpreter_prefixes(python: str) -> list[str]:
    """Return prefix and base_prefix for ``python``, if it can start on the host."""
    if not python or not os.path.exists(python):
        return []
    try:
        output = subprocess.check_output(
            [python, "-c", "import sys; print(sys.prefix); print(sys.base_prefix)"],
            stderr=subprocess.DEVNULL,
            timeout=5,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in output.splitlines() if line.strip()]


def _recreate_symlink(jail: str, link_path: str, target: str) -> None:
    dest = os.path.join(jail, link_path.lstrip("/"))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.lexists(dest):
        return
    os.symlink(target, dest)


def _bind_python_paths(
    jail: str,
    command: list[str],
    home: str,
    ancestors: list[str],
    *,
    readonly: bool = True,
) -> None:
    command_python = command[0] if command else ""
    candidates = [
        sys.executable,
        sys.prefix,
        sys.base_prefix,
        command_python,
        *_interpreter_prefixes(command_python),
        *_interpreter_prefixes(sys.executable),
    ]
    links: list[tuple[str, str]] = []
    prefixes: list[str] = []
    for raw in candidates:
        if not raw or not os.path.lexists(raw):
            continue
        found, resolved = _resolve_links(raw)
        links.extend(found)
        prefixes.append(resolved)
        prefixes.extend(_interpreter_prefixes(resolved))
    bound: set[str] = set()
    for raw in prefixes:
        if not raw:
            continue
        real = os.path.realpath(raw)
        if real in _SYSTEM_ROOTS or _under_system_root(real) or real in bound:
            continue
        if not os.path.exists(real):
            continue
        if _forbidden_home_bind(real, home, ancestors):
            _die("sandbox refused to bind a home directory")
        bound.add(real)
        _bind_ro(real, os.path.join(jail, real.lstrip("/")), readonly=readonly)
    seen: set[str] = set()
    for link_path, target in links:
        if link_path in seen:
            continue
        seen.add(link_path)
        if any(link_path == src or link_path.startswith(src.rstrip("/") + "/") for src in bound):
            continue
        _recreate_symlink(jail, link_path, target)


def _pivot_into(jail: str) -> None:
    _mount(jail, jail, None, MS_BIND | MS_REC)
    old = os.path.join(jail, ".oldroot")
    os.makedirs(old, exist_ok=True)
    os.chdir(jail)
    if _LIBC.pivot_root(b".", b".oldroot") != 0:
        err = ctypes.get_errno()
        _die(f"pivot_root failed: {os.strerror(err)}")
    os.chdir("/")
    if _LIBC.umount2(b"/.oldroot", MNT_DETACH) != 0:
        err = ctypes.get_errno()
        _die(f"umount old root failed: {os.strerror(err)}")
    try:
        os.rmdir("/.oldroot")
    except OSError:
        pass


def _setup_jail(
    workspace: str,
    jail: str,
    command: list[str],
    home: str,
    ancestors: list[str],
    readonly_prefix: bool,
) -> None:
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
    for name in (
        "workspace", "usr", "lib", "lib64", "bin", "sbin", "proc", "dev", "tmp", "opt", "etc",
    ):
        os.makedirs(os.path.join(jail, name), exist_ok=True)
    _mount(workspace, os.path.join(jail, "workspace"), None, MS_BIND)
    for source in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/opt"):
        _bind_ro(source, os.path.join(jail, source.lstrip("/")))
    for name in ("null", "zero", "urandom", "random"):
        _bind_dev(jail, name)
    _mount(
        "tmpfs",
        os.path.join(jail, "tmp"),
        "tmpfs",
        MS_NOSUID | MS_NODEV,
        "mode=1777,size=16m",
    )
    _bind_python_paths(
        jail, command, home, ancestors, readonly=readonly_prefix
    )
    _mount("proc", os.path.join(jail, "proc"), "proc", 0)
    _pivot_into(jail)
    os.chdir("/workspace")


def _parse_args(
    args: list[str],
) -> tuple[str, str, float, int, int, int, int, int, str, list[str], bool, list[str]]:
    if len(args) < 22 or args[0] != "--workspace" or args[2] != "--jail":
        _die(
            "sandbox_child requires --workspace PATH --jail PATH --timeout N "
            "--cpu N --memory N --pids N --nproc N --output N --home PATH "
            "--ancestors LIST --readonly-prefix 0|1 -- argv"
        )
    try:
        timeout = float(args[5])
        cpu = int(args[7])
        memory = int(args[9])
        pids = int(args[11])
        nproc = int(args[13])
        output = int(args[15])
    except (IndexError, ValueError):
        _die("sandbox_child limits are invalid")
    expected = (
        (4, "--timeout"),
        (6, "--cpu"),
        (8, "--memory"),
        (10, "--pids"),
        (12, "--nproc"),
        (14, "--output"),
        (16, "--home"),
        (18, "--ancestors"),
        (20, "--readonly-prefix"),
        (22, "--"),
    )
    for index, flag in expected:
        if args[index] != flag:
            _die("sandbox_child flags are invalid")
    home = args[17]
    ancestors = [item for item in args[19].split("|") if item]
    readonly = args[21] != "0"
    command = args[23:]
    if not command or not home:
        _die("sandbox_child requires a command")
    return (
        args[1],
        args[3],
        timeout,
        cpu,
        memory,
        pids,
        nproc,
        output,
        home,
        ancestors,
        readonly,
        command,
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    (
        workspace,
        jail,
        timeout,
        cpu,
        memory,
        pids,
        nproc,
        output,
        home,
        ancestors,
        readonly,
        command,
    ) = _parse_args(args)
    if not os.path.isdir(workspace):
        _die("sandbox workspace is missing")
    if not os.path.isdir(jail):
        _die("sandbox jail is missing")
    _setup_jail(workspace, jail, command, home, ancestors, readonly)
    _drop_caps()
    if _LIBC.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        _die("could not set dumpable=0")
    _apply_rlimits(
        max(1, cpu),
        max(16 * 1024 * 1024, memory),
        max(1024, output),
        max(2, nproc),
    )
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
    _close_extra_fds()
    return _supervise(command, max(0.1, timeout), max(2, pids))


if __name__ == "__main__":
    raise SystemExit(main())
