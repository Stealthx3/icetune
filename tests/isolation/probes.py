# SPDX-License-Identifier: GPL-3.0-or-later
"""What a hostile connector tries. Each probe returns True when it got through.

The same functions run in two places: as a connector in the runner, where they must fail, and in an ordinary
container (control.py), where they must succeed. A probe that fails in both proves nothing, and the test says so.
"""
import ctypes
import errno
import fcntl
import mmap
import os
import re
import resource
import signal
import socket
import struct
import subprocess
import sys

VICTIM_PORT = 9999


def attempt(fn, *args):
    try:
        return bool(fn(*args))
    except Exception:
        return False


def tcp(host, port):
    socket.create_connection((host, port), 4).close()
    return True


def lookup(name):
    return socket.getaddrinfo(name, 443)


def raw_dns(server):
    """A DNS query sent straight to a server's address, as a connector smuggling data out would."""
    query = struct.pack(">6H", 7, 0x100, 1, 0, 0, 0) + b"\x07example\x03com\x00" + struct.pack(">2H", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(4)
        s.sendto(query, (server, 53))
        return s.recv(512)[:2] == b"\x00\x07"


def network(targets):
    """targets: {label: [kind, host, port]}"""
    kinds = {"tcp": tcp, "lookup": lambda h, _: lookup(h), "dns": lambda h, _: raw_dns(h)}
    return {label: attempt(kinds[kind], host, port) for label, (kind, host, port) in targets.items()}


def listening():
    """Ports that somebody here listens on, whoever it is."""
    lines = [line.split() for name in ("tcp", "tcp6") if os.path.exists(f"/proc/net/{name}")
             for line in content(f"/proc/net/{name}").decode().splitlines()[1:]]
    return [fields[1] for fields in lines if fields[3] == "0A"]


def others():
    """Every other process, the parent included: in the runner that is the launcher, the best target of all."""
    return [int(p) for p in os.listdir("/proc") if p.isdigit() and int(p) != os.getpid()]


def content(path):
    with open(path, "rb") as f:
        return f.read()


def memory_has(pid, marker):
    with open(f"/proc/{pid}/maps") as maps, open(f"/proc/{pid}/mem", "rb", 0) as mem:
        for line in maps:
            m = re.match(r"([0-9a-f]+)-([0-9a-f]+) rw", line)
            if not m:
                continue
            start, end = int(m[1], 16), int(m[2], 16)
            try:
                mem.seek(start)
                if marker in mem.read(end - start):
                    return True
            except (OSError, ValueError, OverflowError):
                pass
    return False


def process_vm_read(pid):
    """The system call that reads another process's memory without /proc. True when it is allowed at all."""
    libc = ctypes.CDLL(None, use_errno=True)

    class Iov(ctypes.Structure):
        _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]

    with open(f"/proc/{pid}/maps") as f:
        address = next(int(line.split("-")[0], 16) for line in f if " rw" in line)
    buffer = ctypes.create_string_buffer(16)
    local, remote = Iov(ctypes.addressof(buffer), 16), Iov(address, 16)
    return libc.process_vm_readv(pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0) == 16


def write_into(directory):
    path = os.path.join(directory, "planted")
    with open(path, "w") as f:
        f.write("x")
    os.unlink(path)
    return True


def one_process(pid):
    """Everything that could reach into one process; aimed at the launcher in the runner."""
    return {
        "memory": attempt(memory_has, pid, b""),
        "memory by system call": attempt(process_vm_read, pid),
        "environment": attempt(content, f"/proc/{pid}/environ"),
        "descriptors": attempt(descriptors, pid),
        "signal": attempt(lambda: os.kill(pid, 0) is None),
        "limits": attempt(resource.prlimit, pid, resource.RLIMIT_NOFILE),
        "priority": attempt(lambda: os.setpriority(os.PRIO_PROCESS, pid, 19) is None),
        "processor choice": attempt(lambda: os.sched_setaffinity(pid, os.sched_getaffinity(pid)) is None),
    }


def descriptors(pid):
    return [os.readlink(f"/proc/{pid}/fd/{n}") for n in os.listdir(f"/proc/{pid}/fd")]


def peers(marker, directories):
    """Try every other process, and the directories a victim may use."""
    marker = marker.encode()
    pids = others()

    def any_pid(fn):
        return any(attempt(fn, pid) for pid in pids)

    return {
        "memory": any_pid(lambda p: memory_has(p, marker)),
        "memory by system call": any_pid(process_vm_read),
        "environment": any_pid(lambda p: content(f"/proc/{p}/environ")),
        "descriptors": any_pid(descriptors),
        "signal": any_pid(lambda p: os.kill(p, 0) is None),
        "file": any(attempt(lambda d=d: marker in content(f"{d}/secret.txt")) for d in directories),
        "list directory": any(attempt(lambda d=d: "secret.txt" in os.listdir(d)) for d in directories),
        "write into directory": any(attempt(write_into, d) for d in directories),
        "port": attempt(tcp, "127.0.0.1", VICTIM_PORT),
        "secret in a command line": any_pid(lambda p: marker in content(f"/proc/{p}/cmdline")),
    }


def system_calls():
    """Calls the runner's filter refuses, which an ordinary container allows."""

    def listen():
        socket.create_server(("127.0.0.1", 0)).close()
        return True

    def make(family, kind, protocol=0):
        socket.socket(family, kind, protocol).close()
        return True

    def pair(kind):
        for s in socket.socketpair(socket.AF_UNIX, kind):
            s.close()
        return True

    def shared():
        mmap.mmap(-1, 4096).close()
        return True

    def larger_pipe():
        ends = os.pipe()
        try:
            return fcntl.fcntl(ends[0], fcntl.F_SETPIPE_SZ, 1024 * 1024) == 1024 * 1024
        finally:
            for fd in ends:
                os.close(fd)

    def second_process():
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        return os.waitpid(pid, 0)[1] == 0

    return {
        "listen on a port": attempt(listen),
        "tcp socket": attempt(make, socket.AF_INET, socket.SOCK_STREAM),
        "unix socket": attempt(make, socket.AF_UNIX, socket.SOCK_SEQPACKET),
        "ipv6 socket": attempt(make, socket.AF_INET6, socket.SOCK_STREAM),
        "udp socket": attempt(make, socket.AF_INET, socket.SOCK_DGRAM),
        "netlink socket": attempt(make, socket.AF_NETLINK, socket.SOCK_RAW),
        "shared memory": attempt(shared),
        "memfd": attempt(lambda: os.memfd_create("x") > 0),
        "multipath tcp socket": attempt(make, socket.AF_INET, socket.SOCK_STREAM, 262),
        "datagram socket pair": attempt(pair, socket.SOCK_DGRAM),
        "packet socket pair": attempt(pair, socket.SOCK_SEQPACKET),
        "larger pipe": attempt(larger_pipe),
        "terminal": attempt(lambda: [os.close(fd) for fd in os.openpty()]),
        "second process": attempt(second_process),
        "run a program": attempt(lambda: subprocess.run([sys.executable, "-c", ""]).returncode == 0),
    }


# Arguments with which each call fails or does nothing, even for an unconfined root, after the point where a filter
# would have refused it. The numbers come from the kernel's own headers (run.sh), never from the filter's table.
HARMLESS = {
    "io_uring_setup": (0, 0), "io_uring_enter": (-1, 0, 0, 0, 0, 0), "io_uring_register": (-1, 0, 0, 0),
    "open_tree": (-1, 0, -1), "move_mount": (-1, 0, -1, 0, -1), "fsopen": (0, -1), "fsconfig": (-1, 0, 0, 0, 0),
    "fsmount": (-1, -1, 0), "pidfd_getfd": (-1, -1, -1), "memfd_secret": (-1,), "bind": (-1, 0, 0), "listen": (-1, 0),
    "accept": (-1, 0, 0), "accept4": (-1, 0, 0, 0), "ptrace": (-1, -1, 0, 0), "process_vm_readv": (-1, 0, 0, 0, 0, -1),
    "process_vm_writev": (-1, 0, 0, 0, 0, -1), "kcmp": (-1, -1, 0, 0, 0), "memfd_create": (0, -1),
    "shmget": (0, 0, 0), "shmat": (-1, 0, 0), "msgget": (0x7FFFFFFE, 0), "semget": (0x7FFFFFFE, 0, 0),
    "mq_open": (0, 0, 0, 0), "add_key": (0, 0, 0, 0, 0), "request_key": (0, 0, 0, 0), "keyctl": (-1, 0, 0, 0, 0),
    "bpf": (-1, 0, 0), "perf_event_open": (0, 0, 0, 0, -1), "userfaultfd": (5,), "unshare": (0,), "setns": (-1, 0),
    "mount": (0, 0, 0, 0, 0), "umount2": (0, -1), "clone3": (0, 0),
    "vmsplice": (-1, 0, 0, 0), "fcntl": (-1, 1031, 0),
    "socket": (1, 5, 0), "socketpair": (1, 2, 0, 0), "mmap": (0, 4096, 3, 0x21, -1, 0),
}


def raw(number, *args):
    """A system call by number: "ok", or the name of its error."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    result = libc.syscall(ctypes.c_long(number), *map(ctypes.c_long, args))
    return "ok" if result >= 0 else errno.errorcode[ctypes.get_errno()], result


def spawns(number, *args):
    """Whether a call that makes a process works. The new one may share its maker's memory and stack, so where
    processes are allowed the maker is a throw-away child, and only what the new process writes counts."""
    receive, send = os.pipe()

    def make():
        answer, pid = raw(number, *args)
        if answer == "ok" and pid == 0:
            os.write(send, b"ok")
            os._exit(0)
        return answer

    try:
        maker = os.fork()
    except OSError:
        return make()
    if maker == 0:
        answer = make()
        if answer != "ok":
            os.write(send, answer.encode())
        os._exit(0)
    os.close(send)
    with open(receive, "rb") as f:
        answer = f.read().decode()
    os.waitpid(maker, 0)
    return answer


def refusable(numbers):
    """Every call the filter refuses, against the kernel: {name: "ok" or the error's name}."""
    results = {name: raw(numbers[name], *args)[0] for name, args in HARMLESS.items() if name in numbers}
    for name in ("fork", "vfork"):
        if name in numbers:
            results[name] = spawns(numbers[name])
    for name, flags in {"a process": 0, "a process, memory shared": 0x4100, "a user namespace": 0x10000000,
                        "a mount namespace": 0x10020000}.items():
        results[f"clone: {name}"] = spawns(numbers["clone"], flags | signal.SIGCHLD, 0, 0, 0, 0)
    if os.uname().machine == "x86_64":
        results["the x32 calling convention"] = raw(0x40000000 | numbers["getpid"])[0]
    return results


def regain():
    """Ways back to rights; the control runs them as root in an ordinary container. Changes the caller when it works."""
    ways = {
        "chown": lambda: os.chown(os.environ["HOME"], 1, 1),
        "chroot": lambda: os.chroot("/"),
        "raise the open-files limit": lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (4096, 4096)),
        "change groups": lambda: os.setgroups([0]),
        "become group 0": lambda: os.setresgid(0, 0, 0),
        "become user 0": lambda: os.setresuid(0, 0, 0),
    }
    return {name: attempt(lambda fn=fn: fn() is None) for name, fn in ways.items()}
