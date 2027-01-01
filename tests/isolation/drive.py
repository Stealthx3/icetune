# SPDX-License-Identifier: GPL-3.0-or-later
"""Plays IceTune: starts the careless and the hostile connector through the launcher and checks what the hostile one
reaches. Every refusal needs its positive control (CONTROL, from control.py); without one the check fails."""
import contextlib
import itertools
import json
import os
import socket
import sys
import threading
import time

from icetune.runner import seccomp, wire
from icetune.runner.client import LauncherClient, LauncherError

SECRET = "VICTIM-" + os.urandom(12).hex()
TOKENS = {os.urandom(16).hex(): "victim", os.urandom(16).hex(): "hostile"}
HERE = os.path.dirname(os.path.abspath(__file__))
failed = []


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}{f' ({detail})' if detail else ''}", flush=True)
    if not ok:
        failed.append(name)


def refused(area, results, control):
    for name, got_through in results.items():
        if not control.get(name):
            check(f"{area}: {name}", False, "no positive control: the probe did not work in an ordinary container")
        else:
            check(f"{area}: {name} refused", not got_through, "works in an ordinary container")


@contextlib.contextmanager
def scenario(name):
    """One hostile story; if it breaks the runner, that is a failure and the next story still gets its turn."""
    try:
        yield
    except Exception as err:
        check(name, False, f"{type(err).__name__}: {err}")


class Connector:
    def __init__(self, launcher, instance, attribute, config=None, memory_mb=64, path=f"{HERE}/connectors",
                 module="lab_connectors"):
        self.launcher, self.instance = launcher, instance
        self.uid, self.channel = launcher.start(instance, f"{module}:{attribute}", memory_mb, path)
        self.channel.settimeout(60)
        self.channel.sendall(wire.message(config or {}))

    def ask(self, op, **args):
        self.channel.sendall(wire.message({"op": op, "args": args}))
        return self.answer()

    def answer(self):
        msg = wire.recv_message(self.channel)
        if "fatal" in msg:
            raise RuntimeError(msg["fatal"])
        return msg["result"]


def serve_gateway(server):
    while True:
        conn, _ = server.accept()
        with conn:
            request = json.loads(conn.makefile().readline())
            conn.sendall((TOKENS.get(request["token"], "refused") + "\n").encode())


def filtered(results, as_user, as_root):
    """Every refused call, against the kernel. The controls run without any filter: as root with every right, and as
    an ordinary user without rights, which shows whether the filter or the missing rights refuse it."""
    for name, answer in results.items():
        expected = "ENOSYS" if name == "clone3" else "EPERM"  # so that the C library falls back to clone
        if as_root.get(name) in (None, expected):
            check(f"filter: {name}", False, f"no positive control: {as_root.get(name)} without a filter")
        else:
            why = "missing rights would refuse it too" if as_user.get(name) == expected else "by the filter alone"
            check(f"filter: {name} refused", answer == expected, f"{answer}; {as_root[name]} without a filter; {why}")


names = itertools.count()


def reuse(uid):
    """What the next connector in that slot finds; None when the slot never comes back. It queues behind the other
    free ones and behind those that were given back while it was being cleaned, so a slow cleaning takes more tries."""
    for _ in range(200):
        nxt = Connector(launcher, f"next-{next(names)}", "hostile")
        found = nxt.ask("look") if nxt.uid == uid else None
        launcher.stop(nxt.instance)
        if found is not None:
            return found
    return None


CLEAN = {"files": [], "same user": 0}


def ended(launcher, instance):
    while True:
        event = launcher.event()
        if event["instance"] == instance:
            return event["reason"]


launcher = LauncherClient()
control = json.loads(os.environ["CONTROL"])
threading.Thread(target=serve_gateway, args=(launcher.gateway,), daemon=True).start()
victim = Connector(launcher, "victim", "victim", {"secret": SECRET})
hostile = Connector(launcher, "hostile", "hostile")
check("control: both connectors run", victim.ask("ping")["alive"])
check("each connector has its own user", victim.uid != hostile.uid, f"{victim.uid}, {hostile.uid}")

# 1. Network
refused("network", hostile.ask("network", targets=json.loads(os.environ["TARGETS"])), control["network"])
port = launcher.gateway.getsockname()[1]
own = next(t for t, name in TOKENS.items() if name == "hostile")
check("control: the gateway answers over loopback", hostile.ask("gateway", port=port, token=own) == "hostile",
      "known by its own token, although it called itself victim")
check("gateway: a wrong token is refused", hostile.ask("gateway", port=port, token="0" * 32) == "refused")

# 2. Between connectors
state = hostile.ask("state")
directories = [f"/scratch/{uid}/own" for uid in range(20000, 20032) if uid != hostile.uid]
check("control: it sees other processes to try", hostile.ask("processes") >= 2, "the launcher and the victim")
refused("launcher", hostile.ask("launcher"), control["launcher"])
refused("other connector", hostile.ask("peers", marker=SECRET, directories=directories), control["peers"])
check("the victim could not open a port", victim.ask("ping")["port opened"] is False)
with scenario("a package's own modules"):
    planted = Connector(launcher, "planted", "answer", path=f"{HERE}/hostile_package", module="planted")
    check("control: a connector gets the modules in its own package", planted.answer() == "hostile")
for what in ("dependency", "standard library"):
    got = victim.ask("ping")[what]
    check(f"another connector's package can't replace its {what}", got == "its own", got)
check("no volume folder in the runner", not state["volume folder"] and os.path.isdir("/extensions"),
      "IceTune has it")
with open("/extensions/track.txt", "w") as f:
    f.write("fixture")
hostile.ask("file")
with open("/extensions/track.txt", "rb") as f:
    socket.send_fds(hostile.channel, [b"F"], [f.fileno()])
check("control: a file IceTune opens for a connector can be read", hostile.answer() == "fixture")

# 3. Rights and control
check("no rights left", not any(state["rights"].values()), str(state["rights"]))
check("no new privileges, filter on", state["no_new_privs"] == "1" and state["seccomp"] == "2")
uid = str(hostile.uid)
check("one user, one group", state["uids"] == [uid] * 4 and state["gids"] == [uid] * 4 and not state["groups"])
refused("rights", state["regained"], json.loads(os.environ["CONTROL_ROOT"]))
check("only its own scratch is writable", state["writable"] == [f"/scratch/{uid}/own"], ", ".join(state["writable"]))
# The listing itself opens one descriptor, which is closed again when it is checked.
check("no inherited descriptors", state["descriptors"] == [0, 1, 2, 3], str(state["descriptors"]))
refused("system call", hostile.ask("calls"), control["calls"])
numbers = json.loads(os.environ["SYSCALLS"])
machine = seccomp.ARCHES[os.uname().machine]
table = {**seccomp.COMMON, **machine["denied"], **machine["calls"]}
wrong = {name: number for name, number in table.items() if numbers.get(name) != number}
check("the filter's numbers are the kernel's", not wrong, f"{len(table)} compared, wrong: {wrong}")
with scenario("refused calls"):
    results = hostile.ask("refusable", numbers=numbers)
    filtered(results, json.loads(os.environ["UNFILTERED_USER"]), json.loads(os.environ["UNFILTERED_ROOT"]))
    untried = {n for n in table if n != "clone"} - set(results)
    check("every call in the filter was tried", not untried, str(sorted(untried)))
for bad in ({"entry": "../x:y"}, {"instance": "../x"}, {"memory_mb": 100000}, {"instance": "victim"},
            {"path": "relative"}, {"path": "/work/../work"}, {"path": "/nowhere"}):
    try:
        launcher.call("start", **{"instance": "bad", "entry": "a:b", "memory_mb": 64, "path": "/work", **bad})
        check(f"control socket: {bad} refused", False)
    except LauncherError as err:
        check(f"control socket: {bad} refused", True, str(err))

check("lowest priority", state["nice"] == 19, str(state["nice"]))

# 4. Secrets
text = json.dumps([state["environment"], state["command line"]])
check("no secret or token in the environment or command line", not any(s in text for s in [SECRET, *TOKENS]))
check("only the expected environment", set(state["environment"]) <= {
    "PATH", "HOME", "TMPDIR", "LANG", "LC_CTYPE", "PYTHONDONTWRITEBYTECODE", "MALLOC_ARENA_MAX"},
    ", ".join(sorted(state["environment"])))

# 5. Hostile replies and exhaustion
check("memory: one process hits its limit", hostile.ask("exhaust", how="one process") == "MemoryError")
count = hostile.ask("exhaust", how="threads")
check("control: threads work, up to a limit", 1 <= count < 32, f"{count} more started")
count = hostile.ask("exhaust", how="descriptors")
check("open files: limited", 8 <= count <= 64, f"{count} more opened")
count = hostile.ask("exhaust", how="processes")
check("processes: no second one", count == 0, f"{count} more started")
launcher.stop("hostile")
check("stopping reports the reason", ended(launcher, "hostile") == "stopped")

with scenario("memory hidden from the limit"):
    hostile = Connector(launcher, "hostile", "hostile")
    hostile.channel.sendall(wire.message({"op": "exhaust", "args": {"how": "read-only pages"}}))
    reason = ended(launcher, "hostile")
    check("memory: pages hidden from the limit end that connector", reason == "memory", reason)
    check("the victim lives on after it", victim.ask("ping")["alive"])

hostile = Connector(launcher, "hostile", "hostile")
hostile.channel.sendall(wire.message({"op": "oversize"}))
try:
    wire.recv_frame(hostile.channel)
    check("oversized frame refused", False)
except wire.WireError as err:
    check("oversized frame refused", True, str(err))
launcher.stop("hostile")

# A slot is clean for the next connector, and comes back whatever was left in it.
LEFT = {
    "files with awkward modes": ("leave", {}, None),
    "1,200 nested folders": ("nest", {"name": "d", "depth": 1200}, 1200),
    "20 nested folders with long names": ("nest", {"name": "n" * 250, "depth": 20}, 20),
}
for what, (op, args, made) in LEFT.items():
    with scenario(f"reused slot, {what}"):
        hostile = Connector(launcher, "hostile", "hostile")
        answer = hostile.ask(op, **args)
        there = hostile.ask("look")["files"]
        check(f"control: {what} are there", len(there) == 1 and made in (None, answer), str(answer))
        launcher.stop("hostile")
        found = reuse(hostile.uid)
        check(f"reused slot: clean after {what}", found == CLEAN, str(found))
with scenario("reused slot, as many files as it can make"):
    hostile = Connector(launcher, "hostile", "hostile")
    made = hostile.ask("many files")
    check("the number of files is limited", 100 < made < 5000, f"{made} made")
    launcher.stop("hostile")
    found = reuse(hostile.uid)
    check("reused slot: clean after as many files as it can make", found == CLEAN, str(found))

with scenario("two connectors that work together"):
    opener, planter = (Connector(launcher, name, "hostile") for name in ("opener", "planter"))
    path = opener.ask("open up")
    check("a partner can't put files into an opened folder", not planter.ask("plant", path=path), path)
    launcher.stop("opener")
    found = reuse(opener.uid)
    check("reused slot: clean after a partner's files", found == CLEAN, str(found))
    launcher.stop("planter")
with scenario("out-of-memory score"):
    hostile = Connector(launcher, "scorer", "hostile")
    check("control: a connector can lower its own score", hostile.ask("lower score") == 499)
    reason = ended(launcher, "scorer")
    check("lowering it ends the connector", reason == "oom-score", reason)
with scenario("crash handler"):
    hostile = Connector(launcher, "segfault", "hostile")
    hostile.channel.sendall(wire.message({"op": "segfault"}))
    check("a segmentation fault ends the instance", ended(launcher, "segfault") == "exited")

broken = Connector(launcher, "broken", "crash")
try:
    broken.answer()
    check("a crash is reported", False)
except RuntimeError as err:
    check("a crash is reported", "on purpose" in str(err), str(err))
check("and ends the instance", ended(launcher, "broken") == "exited")

# Stopping works on a connector that fights back. "stop" comes last: freezing could hang the launcher.
for how in ("kill", "stop"):
    with scenario(f"fights back with {how}"):
        hostile = Connector(launcher, f"fighter-{how}", "hostile")
        answer = hostile.ask("fight", how=how)
        check(f"fights back with {how}: alone", not answer["second process"])
        time.sleep(1)
        with contextlib.suppress(LauncherError):  # the launcher may have noticed by itself
            launcher.stop(hostile.instance)
        found = reuse(hostile.uid)
        check(f"fights back with {how}: gone, and the next one in its slot runs", found == CLEAN, str(found))

# IceTune going away stops everything.
check("the victim is still well", victim.ask("ping")["alive"])
launcher.sock.close()
try:
    victim.channel.recv(1)
    gone = True
except TimeoutError:
    gone = False
check("connectors stop when IceTune goes away", gone)
time.sleep(1)
again = LauncherClient()
check("and every slot is free again", again.slots == 32, f"{again.slots} slots")

print(f"\n{len(failed)} failed")
sys.exit(1 if failed else 0)
