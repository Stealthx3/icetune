# SPDX-License-Identifier: GPL-3.0-or-later
"""The system-call filter every connector process runs under (seccomp BPF, no library needed).

It comes on top of Docker's own filter and closes what user ids and file rights don't:
- no second process, only threads. A connector is one process, so the launcher can stop it for certain and limit it
  as a whole;
- no listening and no other sockets than IPv4 TCP, so a connector has no port another one could reach, no DNS over
  UDP and no Unix sockets to the launcher. Of socket pairs only streams, because a datagram pair receives from
  strangers;
- no larger pipes: what a pipe holds isn't in the process's account, and 64 KiB each is the normal size.
  No vmsplice either, which puts pages into a pipe and could keep far more memory in use than it seems to hold;
- no shared memory (shared mappings, memfd, System V and POSIX IPC), which would outlive the process or escape the
  launcher's count. What sockets, pipes and scratch files hold isn't counted per connector: the limit on open files
  keeps the first two small, and the container's total holds the rest;
- no tracing, namespaces, mounts, keyrings or io_uring (which would go round the filter).
Refused calls fail with EPERM. A process of another architecture's calling convention is killed.
"""
import ctypes
import platform

PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2

LD, JEQ, JGE, JSET, AND, RET = 0x20, 0x15, 0x35, 0x45, 0x54, 0x06
ALLOW, KILL, ERRNO = 0x7FFF0000, 0x80000000, 0x00050000
EPERM, ENOSYS = 1, 38
NR, ARCH, ARG0, ARG1, ARG2, ARG3 = 0, 4, 16, 24, 32, 40  # offsets in struct seccomp_data; little-endian low halves

F_SETPIPE_SZ = 1031
AF_UNIX, AF_INET, SOCK_STREAM, SOCK_TYPE_MASK, IPPROTO_TCP = 1, 2, 1, 0xF, 6
MAP_SHARED = 0x01  # also set in MAP_SHARED_VALIDATE
CLONE_THREAD, CLONE_NEW_ANY = 0x00010000, 0x7E020000

COMMON = {
    "io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427, "open_tree": 428, "move_mount": 429,
    "fsopen": 430, "fsconfig": 431, "fsmount": 432, "pidfd_getfd": 438, "memfd_secret": 447,
}
ARCHES = {
    "x86_64": {
        "audit": 0xC000003E,
        "calls": {"socket": 41, "socketpair": 53, "clone": 56, "clone3": 435, "mmap": 9, "fcntl": 72},
        "denied": {
            "fork": 57, "vfork": 58, "vmsplice": 278,
            "bind": 49, "listen": 50, "accept": 43, "accept4": 288, "ptrace": 101, "process_vm_readv": 310,
            "process_vm_writev": 311, "kcmp": 312, "memfd_create": 319, "shmget": 29, "shmat": 30, "msgget": 68,
            "semget": 64, "mq_open": 240, "add_key": 248, "request_key": 249, "keyctl": 250, "bpf": 321,
            "perf_event_open": 298, "userfaultfd": 323, "unshare": 272, "setns": 308, "mount": 165, "umount2": 166,
        },
    },
    "aarch64": {
        "audit": 0xC00000B7,
        "calls": {"socket": 198, "socketpair": 199, "clone": 220, "clone3": 435, "mmap": 222, "fcntl": 25},
        "denied": {
            "vmsplice": 75,
            "bind": 200, "listen": 201, "accept": 202, "accept4": 242, "ptrace": 117, "process_vm_readv": 270,
            "process_vm_writev": 271, "kcmp": 272, "memfd_create": 279, "shmget": 194, "shmat": 196, "msgget": 186,
            "semget": 190, "mq_open": 180, "add_key": 217, "request_key": 218, "keyctl": 219, "bpf": 280,
            "perf_event_open": 241, "userfaultfd": 282, "unshare": 97, "setns": 268, "mount": 40, "umount2": 39,
        },
    },
}


class Insn(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class Program(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(Insn))]


def supported(machine: str | None = None) -> bool:
    return (machine or platform.machine()) in ARCHES


def build(machine: str) -> list[tuple[int, int, int, int]]:
    """The filter as (code, jump if true, jump if false, value). Every rule ends in a return or falls through."""
    arch = ARCHES[machine]
    calls = arch["calls"]
    deny, no_such_call = (RET, 0, 0, ERRNO | EPERM), (RET, 0, 0, ERRNO | ENOSYS)
    out = [(LD, 0, 0, ARCH), (JEQ, 1, 0, arch["audit"]), (RET, 0, 0, KILL), (LD, 0, 0, NR)]
    if machine == "x86_64":
        out += [(JGE, 0, 1, 0x40000000), deny]  # the x32 calling convention
    for number in sorted({**COMMON, **arch["denied"]}.values()):
        out += [(JEQ, 0, 1, number), deny]
    # The C library falls back to clone, whose flags the filter can read.
    out += [(JEQ, 0, 1, calls["clone3"]), no_such_call]
    # Each block below runs only for its own call (jf skips it) and always returns.
    out += [
        (JEQ, 0, 5, calls["clone"]),
        (LD, 0, 0, ARG0), (JSET, 1, 0, CLONE_NEW_ANY), (JSET, 1, 0, CLONE_THREAD),
        deny,
        (RET, 0, 0, ALLOW),
    ]
    out += [(JEQ, 0, 4, calls["mmap"]), (LD, 0, 0, ARG3), (JSET, 0, 1, MAP_SHARED), deny, (RET, 0, 0, ALLOW)]
    out += [(JEQ, 0, 4, calls["fcntl"]), (LD, 0, 0, ARG1), (JEQ, 0, 1, F_SETPIPE_SZ), deny, (RET, 0, 0, ALLOW)]
    out += [
        (JEQ, 0, 10, calls["socket"]),
        (LD, 0, 0, ARG0), (JEQ, 0, 6, AF_INET),
        (LD, 0, 0, ARG1), (AND, 0, 0, SOCK_TYPE_MASK), (JEQ, 0, 3, SOCK_STREAM),
        (LD, 0, 0, ARG2), (JEQ, 2, 0, 0), (JEQ, 1, 0, IPPROTO_TCP),
        deny,
        (RET, 0, 0, ALLOW),
    ]
    out += [
        (JEQ, 0, 7, calls["socketpair"]),
        (LD, 0, 0, ARG0), (JEQ, 0, 3, AF_UNIX),
        (LD, 0, 0, ARG1), (AND, 0, 0, SOCK_TYPE_MASK), (JEQ, 1, 0, SOCK_STREAM),
        deny,
        (RET, 0, 0, ALLOW),
    ]
    out.append((RET, 0, 0, ALLOW))
    return out


def install() -> None:
    """Apply the filter to this process, for good: children inherit it and nothing can remove it."""
    libc = ctypes.CDLL(None, use_errno=True)
    rules = build(platform.machine())
    insns = (Insn * len(rules))(*rules)
    program = Program(len(rules), insns)
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "no_new_privs")
    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(program), 0, 0):
        raise OSError(ctypes.get_errno(), "seccomp filter")
