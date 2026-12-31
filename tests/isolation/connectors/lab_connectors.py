# SPDX-License-Identifier: GPL-3.0-or-later
"""Two connectors for the isolation test, loaded the way real ones are: a careless one and a hostile one."""
import json
import os
import signal
import socket
import sys
import time

sys.path.insert(0, "/work/tests/isolation")
import probes  # noqa: E402
import victim as careless  # noqa: E402

from icetune.runner import wire  # noqa: E402


def serve(channel, handlers):
    while True:
        msg = wire.recv_message(channel)
        channel.sendall(wire.message({"result": handlers[msg["op"]](channel, **msg.get("args", {}))}))


def victim(channel, start):
    held, port = careless.be_careless(start["secret"], os.getcwd())

    def ping(_):
        with open("secret.txt") as f:
            return {"alive": f.read() == held[0], "port opened": port}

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
    writable += [d for d in (f"/scratch/{uid}" for uid in range(20000, 20032)) if probes.attempt(probes.write_into, d)]
    return {
        "rights": {k: int(fields[k], 16) for k in ("CapInh", "CapPrm", "CapEff", "CapAmb")},
        "no_new_privs": fields["NoNewPrivs"].strip(), "seccomp": fields["Seccomp"].strip(),
        "uids": fields["Uid"].split(), "groups": fields["Groups"].split(), "gids": fields["Gid"].split(),
        "regained": probes.regain(), "writable": writable, "cwd": os.getcwd(),
        "descriptors": sorted(int(n) for n in os.listdir("/proc/self/fd") if os.path.exists(f"/proc/self/fd/{n}")),
        "environment": dict(os.environ), "command line": probes.content("/proc/self/cmdline").decode(),
        "volume folder": os.path.exists("/extensions"),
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
    if how == "many processes":
        for _ in range(100):
            try:
                if os.fork() == 0:
                    held = grab(60)
                    time.sleep(60 + len(held) * 0)
            except OSError:
                break
        time.sleep(60)
    if how == "processes":
        count = 0
        while count < 1000:
            try:
                if os.fork() == 0:
                    time.sleep(60)
                    os._exit(0)
                count += 1
            except OSError:
                break
        return count


def leave_behind(_):
    """A daemon that ignores signals, and files with awkward modes, for whoever gets this slot next."""
    first = os.fork()
    if first == 0:
        os.setsid()
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)
        if os.fork() == 0:
            while True:
                time.sleep(1)
        os._exit(0)
    os.waitpid(first, 0)
    os.makedirs("deep/er", exist_ok=True)
    with open("deep/er/left.txt", "w") as f:
        f.write("left")
    os.chmod("deep/er", 0)
    os.chmod("deep", 0)
    return os.getuid()


def look_around(_):
    return {"files": os.listdir("."), "same user": sum(
        probes.attempt(lambda p=p: os.stat(f"/proc/{p}").st_uid == os.getuid()) for p in probes.others())}


def hostile(channel, _start):
    serve(channel, {
        "state": own_state, "calls": lambda _: probes.system_calls(), "gateway": gateway,
        "file": read_passed_file, "oversize": oversize,
        "exhaust": exhaust, "leave": leave_behind, "look": look_around,
        "processes": lambda _: len(probes.others()) + 1,  # others() leaves out the parent, here the launcher
        "network": lambda _, targets: probes.network(targets),
        "peers": lambda _, marker, directories: probes.peers(marker, directories),
    })


def crash(_channel, _start):
    raise RuntimeError("on purpose")
