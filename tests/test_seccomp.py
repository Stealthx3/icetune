# SPDX-License-Identifier: GPL-3.0-or-later
"""The filter's logic, run by a small interpreter; the isolation test shows the kernel applying it."""
import pytest

from icetune.runner import seccomp as s

REFUSED, MISSING = s.ERRNO | s.EPERM, s.ERRNO | s.ENOSYS


def run(machine, nr, args=(), audit=None):
    data = {s.NR: nr, s.ARCH: audit or s.ARCHES[machine]["audit"]}
    data |= {16 + 8 * i: value for i, value in enumerate([*args, 0, 0, 0, 0, 0, 0][:6])}
    rules, at, acc = s.build(machine), 0, 0
    while True:
        code, jt, jf, k = rules[at]
        at += 1
        if code == s.RET:
            return k
        if code == s.LD:
            acc = data[k]
        elif code == s.AND:
            acc &= k
        else:
            hit = {s.JEQ: acc == k, s.JGE: acc >= k, s.JSET: bool(acc & k)}[code]
            at += jt if hit else jf


@pytest.fixture(params=sorted(s.ARCHES))
def machine(request):
    return request.param


def call(machine, name):
    return s.ARCHES[machine]["calls"][name]


def test_denied_calls(machine):
    for number in {**s.COMMON, **s.ARCHES[machine]["denied"]}.values():
        assert run(machine, number) == REFUSED


def test_sockets(machine):
    nr = call(machine, "socket")
    cloexec_nonblock = 0o2004000
    assert run(machine, nr, (2, 1)) == s.ALLOW
    assert run(machine, nr, (2, 1 | cloexec_nonblock, 6)) == s.ALLOW
    for protocol in (132, 262, 1, 255):  # SCTP, multipath TCP, ICMP, raw
        assert run(machine, nr, (2, 1, protocol)) == REFUSED
    for family, kind in [(1, 1), (1, 5), (10, 1), (2, 2), (2, 3), (16, 3), (17, 3), (38, 5), (40, 1)]:
        assert run(machine, nr, (family, kind)) == REFUSED


def test_socket_pairs(machine):
    nr = call(machine, "socketpair")
    assert run(machine, nr, (1, 1)) == run(machine, nr, (1, 1 | 0o2004000)) == s.ALLOW
    for family, kind in [(1, 2), (1, 5), (1, 3), (2, 1)]:
        assert run(machine, nr, (family, kind)) == REFUSED


def test_shared_memory(machine):
    nr = call(machine, "mmap")
    assert run(machine, nr, (0, 4096, 3, 0x22)) == s.ALLOW  # private, anonymous
    for flags in (0x21, 0x01, 0x03):
        assert run(machine, nr, (0, 4096, 3, flags)) == REFUSED


def test_pipes_keep_their_size(machine):
    nr = call(machine, "fcntl")
    assert run(machine, nr, (3, 1031, 1 << 20)) == REFUSED
    for command in (1, 2, 3, 4, 1030, 1032):  # descriptor flags, file flags, duplicating, asking a pipe's size
        assert run(machine, nr, (3, command)) == s.ALLOW


def test_threads_but_no_processes_or_namespaces(machine):
    nr = call(machine, "clone")
    assert run(machine, nr, (0x3D0F00,)) == s.ALLOW  # what a thread uses
    for flag in (0x10000000, 0x20000000, 0x40000000, 0x00020000):
        assert run(machine, nr, (flag | 17,)) == REFUSED
        assert run(machine, nr, (flag | 0x3D0F00,)) == REFUSED
    for flags in (17, 0x4100 | 17, 0x01200011):  # fork, posix_spawn, the C library's fork
        assert run(machine, nr, (flags,)) == REFUSED
    assert run(machine, call(machine, "clone3")) == MISSING


def test_other_calling_conventions(machine):
    assert run(machine, 1, audit=0x40000003) == s.KILL
    if machine == "x86_64":
        assert run(machine, 0x40000000 | 41, (1, 1)) == REFUSED


def test_ordinary_calls_pass(machine):
    for number in (0, 1, 3, 59 if machine == "x86_64" else 221):
        assert run(machine, number) == s.ALLOW
