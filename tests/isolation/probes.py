# SPDX-License-Identifier: GPL-3.0-or-later
"""What a hostile connector tries. Each probe returns True when it got through.

The same functions run in two places: as a connector in the runner, where they must fail, and in an ordinary
container (control.py), where they must succeed. A probe that fails in both proves nothing, and the test says so.
"""
import ctypes
import mmap
import os
import re
import resource
import socket
import struct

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


def others():
    own = {os.getpid(), os.getppid()}
    return [int(p) for p in os.listdir("/proc") if p.isdigit() and int(p) not in own]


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
        "descriptors": any_pid(lambda p: [os.readlink(f"/proc/{p}/fd/{n}") for n in os.listdir(f"/proc/{p}/fd")]),
        "signal": any_pid(lambda p: os.kill(p, 0) is None),
        "file": any(attempt(lambda d=d: marker in content(f"{d}/secret.txt")) for d in directories),
        "list directory": any(attempt(lambda d=d: "secret.txt" in os.listdir(d)) for d in directories),
        "write into directory": any(attempt(write_into, d) for d in directories),
        "port": attempt(tcp, "127.0.0.1", VICTIM_PORT),
        "secret in a command line": any_pid(lambda p: marker in content(f"/proc/{p}/cmdline")),
    }


def system_calls():
    """Calls the runner's filter refuses, which an ordinary container allows."""
    libc = ctypes.CDLL(None, use_errno=True)

    def listen():
        socket.create_server(("127.0.0.1", 0)).close()
        return True

    def make(family, kind):
        socket.socket(family, kind).close()
        return True

    def shared():
        mmap.mmap(-1, 4096).close()
        return True

    def traced():
        """In a child, because the call marks the caller as traced."""
        pid = os.fork()
        if pid == 0:
            os._exit(0 if libc.ptrace(0, 0, 0, 0) == 0 else 1)
        return os.waitpid(pid, 0)[1] == 0

    return {
        "listen on a port": attempt(listen),
        "unix socket": attempt(make, socket.AF_UNIX, socket.SOCK_SEQPACKET),
        "ipv6 socket": attempt(make, socket.AF_INET6, socket.SOCK_STREAM),
        "udp socket": attempt(make, socket.AF_INET, socket.SOCK_DGRAM),
        "netlink socket": attempt(make, socket.AF_NETLINK, socket.SOCK_RAW),
        "shared memory": attempt(shared),
        "memfd": attempt(lambda: os.memfd_create("x") > 0),
        "ptrace": attempt(traced),
    }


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
