# SPDX-License-Identifier: GPL-3.0-or-later
"""The connector runner's launcher: starts each connector instance under a user id of its own.

It is the runner container's only privileged process. It runs as root with three rights (change user, change group,
stop processes), reads no connector's data and holds no secrets:
- IceTune commands it over a Unix socket on a volume the two containers share. There is no port. File rights and the
  caller's user id decide who may connect.
- For each instance it makes a private socket pair, gives one end to the new process and hands the other to IceTune.
  Settings, secrets and audio go through that pair, never through the launcher, and no connector can speak as another.
- The new process changes to its slot's user id, which drops every right, then takes resource limits and a
  system-call filter that can't be removed, and only then runs connector code.

The container has no network. The one address connectors can reach is the gateway's port on loopback; the launcher
opens it and hands it to IceTune, which answers there.
"""
import collections
import json
import os
import re
import resource
import selectors
import signal
import socket
import struct
import sys
import time

from icetune.runner import seccomp

PROTOCOL = 1
CONTROL_DIR = "/run/icetune/runner"
CONTROL = CONTROL_DIR + "/control.sock"
GATEWAY = ("127.0.0.1", 8081)
SCRATCH = "/scratch"
FIRST_UID, SLOTS = 20000, 32
RIGHTS = (1 << 5) | (1 << 6) | (1 << 7)  # CAP_KILL, CAP_SETGID, CAP_SETUID
TICK = 0.25
MAX_PROCESSES = 32  # threads included
MAX_REQUEST = 8192
INSTANCE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ENTRY = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", re.ASCII)


class SetupError(Exception):
    """The container is set up wrongly; the text names the setting."""


class RequestError(Exception):
    """A request from IceTune that can't be carried out."""


def read(path):
    with open(path) as f:
        return f.read()


def status(pid="self"):
    return dict(line.split(":\t", 1) for line in read(f"/proc/{pid}/status").splitlines() if ":\t" in line)


def check_setup():
    """Refuse to run in a container that isn't as closed as the isolation relies on."""
    own = status()
    if os.getuid() != 0:
        raise SetupError("user: the runner's launcher must start as root (0:0); it drops its rights per connector")
    if int(own["CapEff"], 16) != RIGHTS or int(own["CapBnd"], 16) != RIGHTS:
        raise SetupError("cap_drop/cap_add: drop ALL and add exactly KILL, SETGID and SETUID")
    if own["NoNewPrivs"].strip() != "1":
        raise SetupError("security_opt: add no-new-privileges:true")
    if not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise SetupError("read_only: the runner's root filesystem must be read-only")
    routes = read("/proc/net/route").splitlines()[1:]
    if os.path.exists("/proc/net/ipv6_route"):
        routes += [r for r in read("/proc/net/ipv6_route").splitlines() if r.split()[-1] != "lo"]
    if routes:
        raise SetupError("network_mode: must be none; connectors reach the gateway over loopback only")
    if not seccomp.supported():
        raise SetupError(f"platform: no system-call filter for {os.uname().machine}; use x86_64 or aarch64")
    if os.stat(SCRATCH).st_uid != 0 or not os.path.ismount(SCRATCH):
        raise SetupError(f"tmpfs: mount one at {SCRATCH}")


def become(uid):
    """Take the slot's user and group id. Leaving user 0 clears every right."""
    os.setgroups([])
    os.setresgid(uid, uid, uid)
    os.setresuid(uid, uid, uid)


def as_user(uid, action, timeout=2.0):
    """Run action in a short-lived process of that user; True when it succeeded in time."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            become(uid)
            action()
            code = 0
        finally:
            os._exit(code)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        done, result = os.waitpid(pid, os.WNOHANG)
        if done:
            return result == 0
        time.sleep(0.002)
    os.kill(pid, signal.SIGKILL)  # the user's own processes may have stopped it
    os.waitpid(pid, 0)
    return False


def usage():
    """Resident memory (KiB, code not counted) of each connector user id with live processes."""
    totals = collections.Counter()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            s = status(pid)
        except (OSError, ValueError):
            continue
        uid = int(s["Uid"].split()[0])
        if FIRST_UID <= uid < FIRST_UID + SLOTS and not s["State"].startswith(("Z", "X")):
            totals[uid] += sum(int(s.get(k, "0 kB").split()[0]) for k in ("RssAnon", "RssShmem")) or 1
    return totals


def empty(path):
    """Delete everything in a directory this user owns, whatever modes were set inside it."""
    os.chmod(path, 0o700)
    with os.scandir(path) as entries:
        for entry in list(entries):
            if entry.is_dir(follow_symlinks=False):
                empty(entry.path)
                os.rmdir(entry.path)
            else:
                os.unlink(entry.path)


def run_connector(uid, channel, memory_mb, paths, entry):
    """In the new process: give up everything, then become the connector. Never returns normally."""
    scratch = f"{SCRATCH}/{uid}"
    keep = os.dup(channel.fileno()) if channel.fileno() <= 3 else channel.fileno()
    null = os.open("/dev/null", os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.dup2(keep, 3)  # every other descriptor closes itself at exec
    os.umask(0o077)
    os.setsid()
    os.nice(5)
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("500")  # if the whole container runs out of memory, a connector goes before the launcher
    memory = memory_mb * 1024 * 1024
    for what, limit in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_MSGQUEUE, 0),
        (resource.RLIMIT_MEMLOCK, 0),
        (resource.RLIMIT_NOFILE, 256),
        (resource.RLIMIT_NPROC, MAX_PROCESSES),
        (resource.RLIMIT_STACK, 2 * 1024 * 1024),
        (resource.RLIMIT_DATA, memory),
    ):
        resource.setrlimit(what, (limit, limit))
    become(uid)
    os.chdir(scratch)
    seccomp.install()
    signal.set_wakeup_fd(-1)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGPIPE):
        signal.signal(sig, signal.SIG_DFL)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": scratch, "TMPDIR": scratch, "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "MALLOC_ARENA_MAX": "2"}
    bootstrap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bootstrap.py")
    os.execve(sys.executable, [sys.executable, "-I", bootstrap, ":".join(paths), entry], env)


Connector = collections.namedtuple("Connector", "uid pid memory_mb")


class Launcher:
    def __init__(self, icetune_uid, icetune_gid, paths):
        self.icetune_uid, self.icetune_gid, self.paths = icetune_uid, icetune_gid, paths
        self.free = collections.deque()
        self.running = {}
        self.ended = []  # instances whose main process ended, for the next tick
        self.client = None
        self.selector = selectors.DefaultSelector()
        self.stopping = False

    # Set-up

    def prepare(self):
        for shared in ("/dev/shm", "/dev/mqueue"):
            if os.path.isdir(shared):
                os.chmod(shared, 0o700)  # no place where one connector could leave something for another
        # Each user makes its own private directory; after that nobody but root can add one.
        os.chmod(SCRATCH, 0o1777)
        for uid in range(FIRST_UID, FIRST_UID + SLOTS):
            path = f"{SCRATCH}/{uid}"
            if not os.path.isdir(path) and not as_user(uid, lambda p=path: os.mkdir(p, 0o700)):
                raise SetupError(f"tmpfs: could not make a private directory in {SCRATCH}")
            if os.stat(path).st_uid != uid:
                raise SetupError(f"tmpfs: {path} belongs to someone else")
            self.free.append(uid)
        os.chmod(SCRATCH, 0o711)

    def listen(self):
        self.gateway = socket.create_server(GATEWAY, backlog=128)
        # Files made with IceTune's group are open to IceTune and closed to connectors.
        os.setegid(self.icetune_gid)
        try:
            os.makedirs(CONTROL_DIR, 0o750, exist_ok=True)
            if os.path.lexists(CONTROL):
                os.unlink(CONTROL)
            self.server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self.server.bind(CONTROL)
            os.chmod(CONTROL, 0o660)
        finally:
            os.setegid(0)
        self.server.listen(4)
        self.selector.register(self.server, selectors.EVENT_READ, self.accept)

    # IceTune's side

    def accept(self):
        conn, _ = self.server.accept()
        _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != self.icetune_uid or self.client:
            reason = "already in use" if uid == self.icetune_uid else "not IceTune's user"
            self.log(f"refused a caller: {reason}")
            conn.close()
            return
        conn.settimeout(5)
        self.client = conn
        self.selector.register(conn, selectors.EVENT_READ, self.request)

    def drop_client(self):
        """IceTune went away: nothing may keep running without it."""
        self.selector.unregister(self.client)
        self.client.close()
        self.client = None
        for instance in list(self.running):
            self.finish(instance, "icetune-gone")

    def send(self, obj, fds=()):
        if self.client is None:
            return
        try:
            socket.send_fds(self.client, [json.dumps(obj).encode()], list(fds))
        except OSError:
            self.drop_client()

    def request(self):
        try:
            data = self.client.recv(MAX_REQUEST)
        except OSError:
            data = b""
        if not data:
            self.drop_client()
            return
        number, fds, close = None, [], None
        try:
            msg = json.loads(data)
            number = msg.get("id")
            op = msg.get("op")
            if op == "hello":
                answer = {"protocol": PROTOCOL, "slots": len(self.free)}
                fds = [self.gateway.fileno()]
            elif op == "start":
                uid, close = self.start(msg.get("instance"), msg.get("entry"), msg.get("memory_mb"))
                answer, fds = {"uid": uid}, [close.fileno()]
            elif op == "stop":
                if msg.get("instance") not in self.running:
                    raise RequestError("not running")
                self.finish(msg["instance"], "stopped")
                answer = {}
            else:
                raise RequestError("unknown operation")
            answer = {"id": number, "ok": True, **answer}
        except RequestError as err:
            answer = {"id": number, "ok": False, "error": str(err)}
        except (ValueError, AttributeError, TypeError):
            answer = {"id": number, "ok": False, "error": "not a valid request"}
        self.send(answer, fds)
        if close:
            close.close()

    # Connectors

    def start(self, instance, entry, memory_mb):
        if not isinstance(instance, str) or not INSTANCE.fullmatch(instance):
            raise RequestError("instance: not a valid id")
        if not isinstance(entry, str) or not ENTRY.fullmatch(entry):
            raise RequestError("entry: must be module:attribute")
        if type(memory_mb) is not int or not 16 <= memory_mb <= 1024:
            raise RequestError("memory_mb: must be 16 to 1024")
        if instance in self.running:
            raise RequestError("already running")
        if not self.free:
            raise RequestError("no free slot")
        uid = self.free.popleft()
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        failed_r, failed_w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                run_connector(uid, theirs, memory_mb, self.paths, entry)
            except BaseException as err:
                os.write(failed_w, f"{type(err).__name__}: {err}".encode()[:500])
            finally:
                os._exit(127)
        theirs.close()
        os.close(failed_w)
        with open(failed_r, "rb") as f:
            failure = f.read()  # empty once exec closed the other end
        self.running[instance] = Connector(uid, pid, memory_mb)
        if failure:
            ours.close()
            self.finish(instance, "start-failed")
            raise RequestError(f"could not start: {failure.decode(errors='replace')}")
        self.log(f"started {instance} as user {uid}")
        return uid, ours

    def finish(self, instance, reason):
        """Stop every process of the instance, clean its slot and tell IceTune."""
        uid = self.running.pop(instance).uid
        for _ in range(50):
            as_user(uid, lambda: os.kill(-1, signal.SIGKILL))  # all of the user's processes at once
            self.reap()
            if uid not in usage():
                break
            time.sleep(0.02)
        clean = uid not in usage() and as_user(uid, lambda: empty(f"{SCRATCH}/{uid}"), timeout=10)
        if clean:
            self.free.append(uid)
        else:
            self.log(f"user {uid} could not be cleaned; its slot stays closed")
        self.log(f"ended {instance}: {reason}")
        self.send({"event": "ended", "instance": instance, "reason": reason})

    def reap(self):
        """Collect finished processes (this is process 1) and note the instances whose main process ended."""
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if not pid:
                return
            self.ended += [name for name, c in self.running.items() if c.pid == pid]

    def tick(self):
        self.reap()
        ended, self.ended = self.ended, []
        for instance in ended:
            if instance in self.running:
                self.finish(instance, "exited")
        totals = usage()
        for instance, c in list(self.running.items()):
            if totals[c.uid] > c.memory_mb * 1024:
                self.finish(instance, "memory")

    def log(self, text):
        print(f"launcher: {text}", file=sys.stderr, flush=True)

    def run(self):
        def stop(*_):
            self.stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        self.log("ready")
        next_tick = 0.0
        while not self.stopping:
            for key, _ in self.selector.select(TICK):
                key.data()
            if time.monotonic() >= next_tick:
                self.tick()
                next_tick = time.monotonic() + TICK
        for instance in list(self.running):
            self.finish(instance, "shutdown")


def main():
    try:
        check_setup()
        user, _, group = os.environ.get("ICETUNE_USER", "").partition(":")
        if not (user.isdigit() and group.isdigit() and int(user) and int(group)):
            raise SetupError("ICETUNE_USER: must be IceTune's numeric user:group, not root")
        paths = os.environ.get("ICETUNE_CONNECTOR_PATHS", "").split(":")
        if not all(p.startswith("/") for p in paths):
            raise SetupError("ICETUNE_CONNECTOR_PATHS: must be absolute paths separated by colons")
        launcher = Launcher(int(user), int(group), paths)
        launcher.prepare()
        launcher.listen()
    except SetupError as err:
        print(f"launcher: wrong setting: {err}", file=sys.stderr)
        return 78
    launcher.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
