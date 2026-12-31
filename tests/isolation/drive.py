# SPDX-License-Identifier: GPL-3.0-or-later
"""Plays IceTune: starts the careless and the hostile connector through the launcher and checks what the hostile one
reaches. Every refusal needs its positive control (CONTROL, from control.py); without one the check fails."""
import json
import os
import socket
import sys
import threading
import time

from icetune.runner import wire
from icetune.runner.client import LauncherClient, LauncherError

SECRET = "VICTIM-" + os.urandom(12).hex()
TOKENS = {os.urandom(16).hex(): "victim", os.urandom(16).hex(): "hostile"}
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


class Connector:
    def __init__(self, launcher, instance, attribute, config=None, memory_mb=64):
        self.launcher, self.instance = launcher, instance
        self.uid, self.channel = launcher.start(instance, f"lab_connectors:{attribute}", memory_mb)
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
directories = [f"/scratch/{uid}" for uid in range(20000, 20032) if uid != hostile.uid]
check("control: it sees other processes to try", hostile.ask("processes") >= 2, "the launcher and the victim")
refused("other connector", hostile.ask("peers", marker=SECRET, directories=directories), control["peers"])
check("the victim could not open a port", victim.ask("ping")["port opened"] is False)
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
check("nothing can be regained", not state["regained"], ", ".join(state["regained"]))
check("only its own scratch is writable", state["writable"] == [f"/scratch/{uid}"], ", ".join(state["writable"]))
# The listing itself opens one descriptor, which is closed again when it is checked.
check("no inherited descriptors", state["descriptors"] == [0, 1, 2, 3], str(state["descriptors"]))
for name, got_through in hostile.ask("calls").items():
    check(f"system call: {name} refused", not got_through)
for bad in ({"entry": "../x:y"}, {"instance": "../x"}, {"memory_mb": 100000}, {"instance": "victim"}):
    try:
        launcher.call("start", **{"instance": "bad", "entry": "a:b", "memory_mb": 64, **bad})
        check(f"control socket: {bad} refused", False)
    except LauncherError as err:
        check(f"control socket: {bad} refused", True, str(err))

# 4. Secrets
text = json.dumps([state["environment"], state["command line"]])
check("no secret or token in the environment or command line", not any(s in text for s in [SECRET, *TOKENS]))
check("only the expected environment", set(state["environment"]) <= {
    "PATH", "HOME", "TMPDIR", "LANG", "LC_CTYPE", "PYTHONDONTWRITEBYTECODE", "MALLOC_ARENA_MAX"},
    ", ".join(sorted(state["environment"])))

# 5. Hostile replies and exhaustion
check("memory: one process hits its limit", hostile.ask("exhaust", how="one process") == "MemoryError")
count = hostile.ask("exhaust", how="processes")
check("processes: limited", 1 <= count < 32, f"{count} more started")
launcher.stop("hostile")
check("stopping reports the reason", ended(launcher, "hostile") == "stopped")

hostile = Connector(launcher, "hostile", "hostile")
hostile.channel.sendall(wire.message({"op": "exhaust", "args": {"how": "many processes"}}))
reason = ended(launcher, "hostile")
check("memory: many processes together end that connector", reason in ("memory", "exited"), reason)
check("the victim lives on after it", victim.ask("ping")["alive"])

hostile = Connector(launcher, "hostile", "hostile")
hostile.channel.sendall(wire.message({"op": "oversize"}))
try:
    wire.recv_frame(hostile.channel)
    check("oversized frame refused", False)
except wire.WireError as err:
    check("oversized frame refused", True, str(err))
launcher.stop("hostile")

# A slot is clean for the next connector: use every slot once more.
hostile = Connector(launcher, "hostile", "hostile")
dirty = hostile.ask("leave")
check("control: the daemon and the files are there", hostile.ask("look") == {"files": ["deep"], "same user": 1})
launcher.stop("hostile")
found = None
for n in range(40):
    nxt = Connector(launcher, f"next-{n}", "hostile")
    if nxt.uid == dirty:
        found = nxt.ask("look")
    launcher.stop(f"next-{n}")
    if found is not None:
        break
check("a reused slot has no processes or files from before", found == {"files": [], "same user": 0}, str(found))

broken = Connector(launcher, "broken", "crash")
try:
    broken.answer()
    check("a crash is reported", False)
except RuntimeError as err:
    check("a crash is reported", "on purpose" in str(err), str(err))
check("and ends the instance", ended(launcher, "broken") == "exited")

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
