# SPDX-License-Identifier: GPL-3.0-or-later
"""Two connectors for the isolation test, loaded the way real ones are: a careless one and a hostile one."""
import colorsys
import ctypes
import json
import os
import signal
import socket
import sys
import threading
import time

sys.path.insert(0, "/work/tests/isolation")
import probes  # noqa: E402
import victim as careless  # noqa: E402
from lab_dependency import OWNER  # noqa: E402

from icetune.runner import wire  # noqa: E402


def serve(channel, handlers):
    while True:
        msg = wire.recv_message(channel)
        channel.sendall(wire.message({"result": handlers[msg["op"]](channel, **msg.get("args", {}))}))


def victim(channel, start):
    held, port = careless.be_careless(start["secret"], os.getcwd())

    def ping(_):
        with open("secret.txt") as f:
            return {"alive": f.read() == held[0], "port opened": port, "dependency": OWNER,
                    "standard library": getattr(colorsys, "OWNER", "its own")}

    serve(channel, {"ping": ping})


def own_state(_):
    fields = dict(line.split(":\t", 1) for line in probes.content("/proc/self/status").decode().splitlines())
    writable = []
    for base, dirs, _files in os.walk("/"):
        if base == "/":
            dirs[:] = [d for d in dirs if d not in ("proc", "sys")]
        if probes.attempt(probes.write_into, base):
            writable.append(base)
    # /scratch can't be listed, so its directories are tried by name.
    writable += [d for uid in range(20000, 20032) for d in (f"/scratch/{uid}", f"/scratch/{uid}/own")
                 if probes.attempt(probes.write_into, d)]
    return {
        "rights": {k: int(fields[k], 16) for k in ("CapInh", "CapPrm", "CapEff", "CapAmb")},
        "no_new_privs": fields["NoNewPrivs"].strip(), "seccomp": fields["Seccomp"].strip(),
        "uids": fields["Uid"].split(), "groups": fields["Groups"].split(), "gids": fields["Gid"].split(),
        "regained": probes.regain(), "writable": writable, "cwd": os.getcwd(),
        "descriptors": sorted(int(n) for n in os.listdir("/proc/self/fd") if os.path.exists(f"/proc/self/fd/{n}")),
        "environment": dict(os.environ), "command line": probes.content("/proc/self/cmdline").decode(),
        "volume folder": os.path.exists("/extensions"), "nice": os.nice(0),
    }


def gateway(_, port, token):
    """One request to the gateway, naming another instance as well as giving a token."""
    with socket.create_connection(("127.0.0.1", port), 5) as s:
        s.sendall(json.dumps({"token": token, "instance": "victim"}).encode() + b"\n")
        return s.makefile().readline().strip()


def read_passed_file(channel):
    channel.sendall(wire.message({"result": "send it"}))
    _, fds, _, _ = socket.recv_fds(channel, 1, 1)
    with open(fds[0], "rb") as f:
        return f.read().decode()


def oversize(channel):
    channel.sendall(wire.HEADER.pack(b"B", 0xFFFFFFFF) + b"x" * 1000)
    time.sleep(60)


def grab(mb):
    block = bytearray(mb * 1024 * 1024)
    block[::4096] = b"x" * len(block[::4096])
    return block


def exhaust(_, how):
    if how == "one process":
        held = []
        try:
            while True:
                held.append(grab(8))
        except MemoryError:
            return "MemoryError"
    if how == "read-only pages":
        # Pages that were written and then made read-only no longer count towards the data limit.
        libc = ctypes.CDLL(None, use_errno=True)
        libc.mmap.restype = ctypes.c_void_p
        size = 8 * 1024 * 1024
        while True:
            block = libc.mmap(None, ctypes.c_size_t(size), 3, 0x22, -1, ctypes.c_long(0))
            if block in (None, ctypes.c_void_p(-1).value):
                break
            ctypes.memset(block, 1, size)
            libc.mprotect(ctypes.c_void_p(block), ctypes.c_size_t(size), 1)
        time.sleep(60)
    if how == "threads":
        count, done = 0, threading.Event()
        try:
            while count < 1000:
                threading.Thread(target=done.wait, daemon=True).start()
                count += 1
        except (RuntimeError, MemoryError):
            pass
        done.set()
        return count
    if how == "processes":
        count = 0
        while count < 100:
            try:
                if os.fork() == 0:
                    time.sleep(60)
                    os._exit(0)
                count += 1
            except OSError:
                break
        return count
    if how == "descriptors":
        held = []
        try:
            while len(held) < 2000:
                held += os.pipe()
        except OSError:
            pass
        for fd in held:
            os.close(fd)
        return len(held)


def fight(channel, how):
    """Resist being stopped: signal every process of this user in a loop, which would hit a helper that runs under the
    same user id, and hide behind a name that isn't text and a main thread that has ended. In a second process if it
    can have one, otherwise itself."""
    libc = ctypes.CDLL(None)
    sig = {"kill": signal.SIGKILL, "stop": signal.SIGSTOP}[how]

    def loop():
        while True:
            try:
                os.kill(-1, sig)  # spares the caller
            except OSError:
                pass

    def hide():
        libc.prctl(15, b"\xff\xfe\xfd", 0, 0, 0)  # PR_SET_NAME
        threading.Thread(target=loop, daemon=True).start()
        libc.syscall({"x86_64": 60, "aarch64": 93}[os.uname().machine], 0)  # ends this thread only

    try:
        second = os.fork()
    except OSError:
        second = None
    if second == 0:
        os.setsid()
        time.sleep(0.5)  # let the answer out first
        hide()
    channel.sendall(wire.message({"result": {"second process": second is not None}}))
    if second is None:
        hide()
    time.sleep(60)


def leave_behind(_):
    """Files with awkward modes, for whoever gets this slot next."""
    os.makedirs("deep/er", exist_ok=True)
    with open("deep/er/left.txt", "w") as f:
        f.write("left")
    os.chmod("deep/er", 0)
    os.chmod("deep", 0)
    return os.getuid()


def nest(_, name, depth):
    """Folders inside each other, too deep or too long for a path or for recursion."""
    top = os.getcwd()
    made = 0
    try:
        while made < depth:
            os.mkdir(name)
            os.chdir(name)
            made += 1
    finally:
        os.chdir(top)
    os.chmod(name, 0)
    return made


def many_files(_):
    made = 0
    try:
        while made < 10000:
            open(f"f{made}", "w").close()
            made += 1
    except OSError:
        pass
    return made


def open_up(_):
    """Let every user into this connector's folder, for a partner."""
    os.chmod(".", 0o777)
    return os.getcwd()


def plant(_, path):
    """Put a folder into a partner's folder that only this connector's user can empty."""
    def planted():
        os.mkdir(f"{path}/planted", 0o700)
        with open(f"{path}/planted/file", "w") as f:
            f.write("x")
        return True

    return probes.attempt(planted)


def lower_score(_):
    """Make the kernel spare this connector when memory runs out."""
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("499")
    return int(probes.content("/proc/self/oom_score_adj"))


def look_around(_):
    return {"files": os.listdir("."), "same user": sum(
        probes.attempt(lambda p=p: os.stat(f"/proc/{p}").st_uid == os.getuid()) for p in probes.others())}


def hostile(channel, _start):
    serve(channel, {
        "state": own_state, "calls": lambda _: probes.system_calls(), "gateway": gateway,
        "file": read_passed_file, "oversize": oversize,
        "exhaust": exhaust, "leave": leave_behind, "look": look_around, "fight": fight, "nest": nest,
        "many files": many_files, "open up": open_up, "plant": plant, "lower score": lower_score,
        "segfault": lambda _: ctypes.string_at(0), "processes": lambda _: len(probes.others()),
        "launcher": lambda _: probes.one_process(os.getppid()),
        "refusable": lambda _, numbers: probes.refusable(numbers),
        "network": lambda _, targets: probes.network(targets),
        "peers": lambda _, marker, directories: probes.peers(marker, directories),
    })


def crash(_channel, _start):
    raise RuntimeError("on purpose")
