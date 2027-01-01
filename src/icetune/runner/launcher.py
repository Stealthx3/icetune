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
- The filter allows threads but no second process, so a connector is exactly one process. The launcher is its parent:
  it stops it by process id as root and waits until the kernel confirms the end, before anyone gets the slot again.

The container has no network. The one address connectors can reach is the gateway's port on loopback; the launcher
opens it and hands it to IceTune, which answers there.
"""
import collections
import contextlib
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
from dataclasses import dataclass

from icetune.runner import seccomp

PROTOCOL = 1
CONTROL_DIR = "/run/icetune/runner"
CONTROL = CONTROL_DIR + "/control.sock"
GATEWAY = ("127.0.0.1", 8081)
SCRATCH = "/scratch"
# Docker makes the ones in /dev itself; the launcher closes those that anyone could write to (`prepare`).
# /dev/console is there with `tty: true`; connectors have a session of their own, without a terminal.
NEEDED_PLACES = {SCRATCH, "/run/icetune", "/proc", "/dev", "/dev/shm", "/dev/mqueue", "/dev/pts", "/dev/console"}
# The host's own namespaces always have these numbers (include/linux/proc_ns.h).
HOST_NAMESPACES = {"ipc": "ipc:[4026531839]", "pid": "pid:[4026531836]"}
FIRST_UID, SLOTS = 20000, 32
RIGHTS = (1 << 5) | (1 << 6) | (1 << 7)  # CAP_KILL, CAP_SETGID, CAP_SETUID
TICK = 0.25
MAX_THREADS = 32
MAX_FILES = 64  # also bounds what pipes and socket buffers hold, which no limit counts
MAX_SCRATCH_FILES = 65536
OOM_SCORE = 500  # if the container runs out of memory, a connector goes before the launcher
RETRY = 5.0  # seconds until a failed cleaning is tried again
ADDRESS_ROOM = 256  # MiB of address space beyond the memory limit: code, and room the allocator only reserves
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
    with open(f"/proc/{pid}/status", "rb") as f:  # a process may give itself a name that isn't text
        lines = f.read().decode(errors="replace").split("\n")
    return dict(line.split(":\t", 1) for line in lines if ":\t" in line)


def container_memory():
    """The container's memory limit in MiB, so that IceTune starts no more than fit; None when there is no limit."""
    try:
        limit = read("/sys/fs/cgroup/memory.max").strip()
    except OSError:
        return None  # an older control-group layout
    return int(limit) // (1024 * 1024) if limit.isdigit() else None


def unexpected_places(mounts: str) -> list[str]:
    """Writable mounts, from the text of /proc/self/mountinfo, that the runner doesn't need. Connectors could leave each
    other files there, outside every limit. Podman adds some to a read-only container on its own."""
    found = []
    for line in mounts.splitlines():
        mount, _, filesystem = line.partition(" - ")
        path, options = mount.split()[4:6]
        read_only = "ro" in options.split(",") or "ro" in filesystem.split()[2].split(",")
        if not read_only and path not in NEEDED_PLACES and not path.startswith("/proc/"):
            found.append(path)
    return sorted(found)


def not_its_own(mounts: str) -> list[str]:
    """Places in /dev, from the text of /proc/self/mountinfo, that aren't the container's own. `prepare` closes them to
    other users, which on the host's would take shared memory or terminals away from the host's programs."""
    found = []
    for line in mounts.splitlines():
        mount, _, filesystem = line.partition(" - ")
        path = mount.split()[4]
        kind, source, options = filesystem.split()[:3]
        # Docker and Podman name a container's own shared memory "shm". The host's first set of terminals has another
        # mode for its ptmx than every later one.
        if path == "/dev/shm" and (kind, source) != ("tmpfs", "shm") \
                or path == "/dev/pts" and (kind != "devpts" or "ptmxmode=000" in options.split(",")) \
                or path == "/dev" and kind != "tmpfs":
            found.append(path)
    return sorted(found)


def check_setup():
    """Refuse to run in a container that isn't as closed as the isolation relies on. Changes nothing."""
    for kind, hosts in HOST_NAMESPACES.items():
        if os.readlink(f"/proc/self/ns/{kind}") == hosts:
            raise SetupError(f"{kind}: must not be host; connectors would share it with the host's programs")
    if places := not_its_own(read("/proc/self/mountinfo")):
        raise SetupError(f"ipc/volumes: these must be the container's own: {', '.join(places)}")
    own = status()
    if os.getuid() != 0:
        raise SetupError("user: the runner's launcher must start as root (0:0); it drops its rights per connector")
    if int(own["CapEff"], 16) != RIGHTS or int(own["CapBnd"], 16) != RIGHTS:
        raise SetupError("cap_drop/cap_add: drop ALL and add exactly KILL, SETGID and SETUID")
    if own["NoNewPrivs"].strip() != "1":
        raise SetupError("security_opt: add no-new-privileges:true")
    if own["Seccomp"].strip() != "2":
        raise SetupError("security_opt: leave Docker's own seccomp filter on; the connectors' filter builds on it")
    if not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise SetupError("read_only: the runner's root filesystem must be read-only")
    routes = read("/proc/net/route").splitlines()[1:]
    if os.path.exists("/proc/net/ipv6_route"):
        routes += [r for r in read("/proc/net/ipv6_route").splitlines() if r.split()[-1] != "lo"]
    if routes:
        raise SetupError("network_mode: must be none; connectors reach the gateway over loopback only")
    if not seccomp.supported():
        raise SetupError(f"platform: no system-call filter for {os.uname().machine}; use x86_64 or aarch64")
    if not os.path.ismount(SCRATCH) or os.stat(SCRATCH).st_uid != 0:
        raise SetupError(f"tmpfs: mount one at {SCRATCH}, owned by root")
    if places := unexpected_places(read("/proc/self/mountinfo")):
        raise SetupError(f"volumes/tmpfs: nothing but {SCRATCH} and /run/icetune may be writable, and these are: "
                         f"{', '.join(places)}")
    if not 0 < os.statvfs(SCRATCH).f_files <= MAX_SCRATCH_FILES:
        raise SetupError(f"tmpfs: limit the number of files in {SCRATCH} with nr_inodes, such as nr_inodes=4096")


def become(uid):
    """Take the slot's user and group id. Leaving user 0 clears every right."""
    os.setgroups([])
    os.setresgid(uid, uid, uid)
    os.setresuid(uid, uid, uid)


def fork_as(uid, action):
    """Start a process that does one thing as that user; its exit status is 0 when it worked."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            become(uid)
            action()
            code = 0
        finally:
            os._exit(code)
    return pid


def as_user(uid, action, timeout=2.0):
    """Run action in a short-lived process of that user; True when it succeeded in time. Only for a user id that has
    no connector running, which could otherwise signal it."""
    try:
        pid = fork_as(uid, action)
    except OSError:
        return False
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        done, result = os.waitpid(pid, os.WNOHANG)
        if done:
            return result == 0
        time.sleep(0.002)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    return False


def usage(pid):
    """Resident memory of a connector in KiB, code not counted; None once its main thread has ended."""
    s = status(pid)
    if s["State"].startswith(("Z", "X")):
        return None
    return sum(int(s.get(k, "0 kB").split()[0]) for k in ("RssAnon", "RssShmem"))


def oom_score(pid):
    return int(read(f"/proc/{pid}/oom_score_adj"))


def own_folder(uid):
    """The connector's own directory. The one above it belongs to root, and only this user's group may pass through
    it, so a connector can't open its files to another one, whatever modes it sets."""
    return f"{SCRATCH}/{uid}/own"


def empty(path):
    """Delete everything in a directory this user owns, whatever modes, names or depth it finds.

    No recursion and no long paths: what lies inside a folder moves up to the top before the folder goes, so at most
    two directories are open at a time, however deep the nesting is."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    os.chmod(path, 0o700)
    top = os.open(path, flags)
    prefix, moved = os.urandom(16).hex(), 0  # a name nobody could have put there
    while True:
        with os.scandir(top) as entries:
            found = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
        if not found:
            break
        for name, is_dir in found:
            if not is_dir:
                os.unlink(name, dir_fd=top)
                continue
            os.chmod(name, 0o700, dir_fd=top)
            inner = os.open(name, flags, dir_fd=top)
            with os.scandir(inner) as entries:
                inside = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
            for child, child_is_dir in inside:
                if child_is_dir:
                    os.chmod(child, 0o700, dir_fd=inner)  # moving a folder changes its "..", which needs write access
                    os.rename(child, f"{prefix}-{moved}", src_dir_fd=inner, dst_dir_fd=top)
                    moved += 1
                else:
                    os.unlink(child, dir_fd=inner)
            os.close(inner)
            os.rmdir(name, dir_fd=top)
    os.close(top)


def run_connector(uid, channel, memory_mb, path, entry):
    """In the new process: give up everything, then become the connector. Never returns normally."""
    scratch = own_folder(uid)
    keep = os.dup(channel.fileno()) if channel.fileno() <= 3 else channel.fileno()
    null = os.open("/dev/null", os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.dup2(keep, 3)  # every other descriptor closes itself at exec
    os.umask(0o077)
    os.setsid()
    os.nice(19)  # the launcher must get its turn however busy the connectors are
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write(str(OOM_SCORE))
    memory = memory_mb * 1024 * 1024
    for what, limit in (
        # 1, not 0: when the host hands crashes to a program, the kernel ignores 0 and gives it the connector's memory,
        # secrets included. 1 is the value it takes as "no dump" there, and it is too small for a file.
        (resource.RLIMIT_CORE, 1),
        (resource.RLIMIT_MSGQUEUE, 0),
        (resource.RLIMIT_MEMLOCK, 0),
        (resource.RLIMIT_NOFILE, MAX_FILES),
        (resource.RLIMIT_NPROC, MAX_THREADS),
        (resource.RLIMIT_STACK, 2 * 1024 * 1024),
        # Data is what an honest connector meets. Pages made read-only after writing escape it, so the address space
        # is limited too, and the launcher watches resident memory.
        (resource.RLIMIT_DATA, memory),
        (resource.RLIMIT_AS, memory + ADDRESS_ROOM * 1024 * 1024),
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
    os.execve(sys.executable, [sys.executable, "-I", bootstrap, path or "", entry], env)


@dataclass
class Connector:
    uid: int
    pid: int
    memory_mb: int
    ended: bool = False  # the kernel confirmed it; until then the process id can't belong to anyone else
    retry: float = 0.0  # when to try again to end it and clean its slot


class Launcher:
    def __init__(self, icetune_uid, icetune_gid):
        self.icetune_uid, self.icetune_gid = icetune_uid, icetune_gid
        self.free = collections.deque()
        self.running = {}
        self.closing = {}  # by user id: connectors whose slot isn't free again yet
        self.cleaners = {}  # process id: user id
        self.client = None
        self.selector = selectors.DefaultSelector()
        self.stopping = False

    # Set-up

    def prepare(self):
        for shared in ("/dev/shm", "/dev/mqueue", "/dev/pts"):
            if os.path.isdir(shared):
                os.chmod(shared, 0o700)  # no place where one connector could leave something for another
        os.chmod(SCRATCH, 0o711)
        for uid in range(FIRST_UID, FIRST_UID + SLOTS):
            above, own = f"{SCRATCH}/{uid}", own_folder(uid)
            if not os.path.isdir(above):
                os.setegid(uid)  # the directory gets this group
                try:
                    os.mkdir(above)
                finally:
                    os.setegid(0)
                os.chmod(above, 0o770)  # the user makes its own one inside; after that nobody can add any
                made = as_user(uid, lambda p=own: os.mkdir(p, 0o700))
                os.chmod(above, 0o710)
                if not made:
                    raise SetupError(f"tmpfs: could not make a private directory in {SCRATCH}")
            self.free.append(uid)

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
                answer = {"protocol": PROTOCOL, "slots": len(self.free), "memory_mb": container_memory()}
                fds = [self.gateway.fileno()]
            elif op == "start":
                uid, close = self.start(msg.get("instance"), msg.get("path"), msg.get("entry"), msg.get("memory_mb"))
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
        except OSError as err:  # such as no room for another process; the other connectors carry on
            answer = {"id": number, "ok": False, "error": f"could not {op}: {err.strerror}"}
        except (ValueError, AttributeError, TypeError):
            answer = {"id": number, "ok": False, "error": "not a valid request"}
        self.send(answer, fds)
        if close:
            close.close()

    # Connectors

    def start(self, instance, path, entry, memory_mb):
        if not isinstance(instance, str) or not INSTANCE.fullmatch(instance):
            raise RequestError("instance: not a valid id")
        if path is not None and not (
            isinstance(path, str) and path.startswith("/") and os.path.normpath(path) == path and os.path.isdir(path)
        ):
            raise RequestError("path: must be the absolute path of the connector's own directory")
        if not isinstance(entry, str) or not ENTRY.fullmatch(entry):
            raise RequestError("entry: must be module:attribute")
        if type(memory_mb) is not int or not 32 <= memory_mb <= 1024:
            raise RequestError("memory_mb: must be 32 to 1024")
        if instance in self.running:
            raise RequestError("already running")
        end = time.monotonic() + 2
        while not self.free and self.cleaners and time.monotonic() < end:
            self.reap()  # a slot is being cleaned right now
            time.sleep(0.002)
        if not self.free:
            raise RequestError("no free slot")
        with contextlib.ExitStack() as undo:
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            undo.callback(ours.close)
            undo.callback(theirs.close)
            failed_r, failed_w = os.pipe()
            undo.callback(os.close, failed_r)
            undo.callback(os.close, failed_w)
            pid = os.fork()
            undo.pop_all()
        uid = self.free.popleft()
        if pid == 0:
            try:
                run_connector(uid, theirs, memory_mb, path, entry)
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
        """Stop the instance, tell IceTune and have its slot cleaned."""
        connector = self.running.pop(instance)
        self.close_slot(connector)
        self.log(f"ended {instance}: {reason}")
        self.send({"event": "ended", "instance": instance, "reason": reason})

    def close_slot(self, connector):
        """End the connector for certain and empty its folder, in a process of its own so that nobody waits for it.
        The slot is free again once that worked; until then `tick` tries again."""
        self.closing[connector.uid] = connector
        ended = self.kill(connector)
        connector.retry = time.monotonic() + RETRY  # from now: `kill` may have waited for seconds
        if not ended:
            self.log(f"user {connector.uid}: its process doesn't end; will try again")
            return
        with contextlib.suppress(OSError):  # no room for a process now
            pid = fork_as(connector.uid, lambda: empty(own_folder(connector.uid)))
            self.cleaners[pid] = connector.uid

    def kill(self, connector):
        """End a connector with all its threads; True once the kernel confirms it. Nothing a connector does can
        prevent or outlive this: it is one process, and root's signal needs no help from its user id."""
        if not connector.ended:
            os.kill(connector.pid, signal.SIGKILL)
        end = time.monotonic() + 5
        while not connector.ended and time.monotonic() < end:
            connector.ended = os.waitpid(connector.pid, os.WNOHANG)[0] != 0
            if not connector.ended:
                time.sleep(0.002)
        return connector.ended

    def reap(self):
        """Collect finished processes (this is process 1): cleaners free their slot, connectors are marked as ended."""
        while True:
            try:
                pid, result = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if not pid:
                return
            if pid in self.cleaners:
                uid = self.cleaners.pop(pid)
                if result == 0:
                    del self.closing[uid]
                    self.free.append(uid)
                else:
                    self.log(f"user {uid}: its folder could not be emptied; will try again")
                continue
            for connector in [*self.running.values(), *self.closing.values()]:
                if connector.pid == pid:
                    connector.ended = True

    def tick(self):
        self.reap()
        for uid, connector in self.closing.items():
            if uid not in self.cleaners.values() and time.monotonic() >= connector.retry:
                self.close_slot(connector)
        for instance, connector in list(self.running.items()):
            if instance not in self.running:
                continue  # IceTune went away while an earlier one was being ended
            used = None if connector.ended else usage(connector.pid)
            if used is None:
                self.finish(instance, "exited")
            elif used > connector.memory_mb * 1024:
                self.finish(instance, "memory")
            elif oom_score(connector.pid) < OOM_SCORE:
                self.finish(instance, "oom-score")  # it may lower its own, which would put honest ones first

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
        launcher = Launcher(int(user), int(group))
        launcher.prepare()
        launcher.listen()
    except SetupError as err:
        print(f"launcher: wrong setting: {err}", file=sys.stderr)
        return 78
    launcher.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
