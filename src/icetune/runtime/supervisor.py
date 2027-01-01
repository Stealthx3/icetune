# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs connector instances: starts each through the runner, checks what it answers, and starts it again with a growing
delay when it ends. Every connector has limits on what it may send, leave open and use, so that one which misbehaves
costs the others little."""
import asyncio
import contextlib
import logging
import random
import time
import traceback
from pathlib import Path

from icetune import manifest as manifests
from icetune.manifest import Manifest
from icetune.runner import wire
from icetune.runner.client import AsyncLauncher, LauncherError
from icetune.runner.launcher import CONTROL
from icetune.runtime import results, settings, urls
from icetune.runtime.channel import CallError, Channel
from icetune.runtime.files import Folder
from icetune.runtime.gateway import Gateway

logger = logging.getLogger("icetune.connectors")

BUILT_IN = Path(__file__).resolve().parents[1] / "connectors"
START_TIMEOUT = 30
CALL_TIMEOUT = 20
AUDIO_TIMEOUT = 30
STOP_TIMEOUT = 2  # for the connector's own stop(), once its channel is closed
RESERVED_MB = 96  # of the runner's memory, for its launcher and the connectors' scratch files (64 MB)
MAX_DELAY = 300
HEALTHY_AFTER = 120  # seconds of running after which an end counts as the first again
LOG_LINES = 60  # a minute, per instance
AT_HOME = "This address is in your home network. IceTune can't reach it in this version{}."
AT_HOME_ENTRY = ("An entry that an app asked for leads into your home network. IceTune can't reach it in this version.")
NOT_RUNNING = "the connector isn't running"  # why not is for the administrator: see Instance.problem


def built_in() -> dict[str, Manifest]:
    """The connectors that come with IceTune, found without importing their code. Custom ones arrive with the 0.4 beta
    and are found by their packages' entry points."""
    found = [manifests.load(p.read_bytes(), built_in=True) for p in sorted(BUILT_IN.glob("*/connector.yaml"))]
    return {m.id: m for m in found}


def delay(attempt: int) -> float:
    """Seconds to wait before start number `attempt` (from 1) after a failure: 1, 2, 4 and so on, up to MAX_DELAY,
    less up to a quarter so that instances that failed together don't start together."""
    return min(MAX_DELAY, 2 ** min(attempt - 1, 20)) * random.uniform(0.75, 1)


class Instance:
    """One connector instance. `status` is starting, ok, failed or stopped; `problem` says why it isn't ok."""

    def __init__(self, supervisor, name: str, manifest: Manifest, values: dict, package: str | None):
        self.supervisor, self.name, self.manifest, self.package = supervisor, name, manifest, package
        self.connector = manifest.id
        self.settings = settings.resolve(manifest, values)
        self.secrets = settings.secrets(manifest, self.settings)
        self.folder = Folder(supervisor.extensions / manifest.id)
        self.redact = urls.Redactor(settings.secrets(manifest, self.settings, possible=True))
        tokens = settings.tokens(manifest, self.settings)
        self.checker = results.Checker(manifest, self.settings, self.secrets, self.log, tokens)
        self.line = supervisor.gateway.line(manifest, self.settings, self.secrets, tokens)
        self.channel = None
        self.title = manifest.name  # what people see; the administrator may give it another one
        self.status, self.problem, self.starts = "starting", None, 0
        self.lines = line_limit()
        self.task = None

    # Running

    async def run(self):
        attempt = 0
        while True:
            launcher = await self.supervisor.connected()
            self.status = "starting"
            began = time.monotonic()
            try:
                await self._session(launcher)
            except (CallError, LauncherError, wire.WireError, OSError) as err:
                self.problem = self.refusal or self.redact(str(err))
            except Exception:
                logger.error("%s: unexpected: %s", self.name, self.redact(traceback.format_exc(), 20_000))
                self.problem = "a fault in IceTune; see its log"
            self.status = "failed"
            if launcher.closed.done():
                attempt = 0  # the runner went away, which isn't this connector's doing
                continue
            attempt = 1 if time.monotonic() - began > HEALTHY_AFTER else attempt + 1
            wait = delay(attempt)
            logger.warning("%s: ended: %s; next start in %.0f s", self.name, self.problem, wait)
            await asyncio.sleep(wait)

    async def _session(self, launcher):
        """One life of the connector's process. Always raises: the reason it ended."""
        memory = self.manifest.memory_mb
        with self.supervisor.room(memory):
            self.starts += 1
            sock = task = None
            try:
                sock = await launcher.start(self.name, self.manifest.entry, memory, self.package)
                reader, writer = await asyncio.open_connection(sock=sock)
                channel = Channel(reader, writer, self.folder, self.log, self.redact, self.line.fetch)
                start = {"api": self.manifest.data["api"], "instance": self.name, "settings": self.settings}
                task = asyncio.create_task(channel.run(start))
                done, _ = await asyncio.wait([task, channel.ready], timeout=START_TIMEOUT,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    raise CallError("failed", f"not ready within {START_TIMEOUT} seconds")
                if not task.done():
                    self.channel, self.status, self.problem = channel, "ok", None
                    logger.info("%s: running", self.name)
                try:
                    await task
                except CallError as err:
                    if err.kind != "unavailable":
                        raise
                    raise CallError("unavailable", await self._why(launcher)) from None
            finally:
                self.channel = None
                try:
                    if task:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        with contextlib.suppress(TimeoutError, LauncherError):
                            async with asyncio.timeout(STOP_TIMEOUT):
                                await asyncio.shield(launcher.ended(self.name))
                    elif sock:
                        sock.close()
                finally:
                    # Always, even if the start was given up (the runner may have made the process by then) or the
                    # instance is removed during the wait above. Usually it has ended by itself, an error here.
                    with contextlib.suppress(LauncherError):
                        await launcher.stop(self.name)

    async def _why(self, launcher):
        reasons = {"memory": f"it used more than its {self.manifest.memory_mb} MB of memory", "exited": "it crashed",
                   "oom-score": "it tried to be spared when memory runs out", "stopped": "it was stopped"}
        try:
            async with asyncio.timeout(5):
                reason = await asyncio.shield(launcher.ended(self.name))
        except (TimeoutError, LauncherError):
            return "the connector closed its channel"
        return reasons.get(reason, reason)

    @property
    def note(self) -> str | None:
        """What the connector says to the administrator while it runs."""
        return self.channel.note if self.channel else None

    @property
    def refusal(self) -> str | None:
        """Why IceTune refused the last request, if the address leads into the home network. The connector and apps
        never learn that: with names of its choice a connector could find out what is there."""
        if self.line.content_at_home:
            return AT_HOME_ENTRY
        if not self.line.at_home:
            return None
        kinds = {s["type"] for s in self.manifest.data.get("settings", [])}
        files = "playlist" in self.manifest.content and "path" in kinds
        return AT_HOME.format("; put the playlist file into the folder instead" if files else "")

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.line.close()
        self.status, self.problem = "stopped", None

    def log(self, line):
        if self.lines(time.monotonic()):
            logger.info("%s: %s", self.name, self.redact(line))

    # Calls

    async def _call(self, capability, op, timeout=None, **args):
        if capability and capability not in self.manifest.capabilities:
            raise CallError("failed", f"{self.manifest.id} can't {capability}")
        if not self.channel:
            raise CallError("unavailable", NOT_RUNNING)
        return await self.channel.call(op, timeout or CALL_TIMEOUT, **args)

    def _checked(self, check, *args):
        try:
            return check(*args)
        except results.ResultError as err:
            problem = self.redact(str(err), 500)
            logger.warning("%s: refused an answer: %s", self.name, problem)
            raise CallError("failed", f"the connector's answer was refused: {problem}") from None

    async def search(self, query: str, kinds: list[str], limit: int, cursor: str | None = None, timeout=None):
        answer = await self._call("search", "search", timeout, query=query, kinds=kinds, limit=limit, cursor=cursor)
        return self._checked(self.checker.page, answer, limit)

    async def browse(self, parent: str | None, limit: int, cursor: str | None = None, timeout=None):
        answer = await self._call("browse", "browse", timeout, parent=parent, limit=limit, cursor=cursor)
        return self._checked(self.checker.page, answer, limit)

    async def item(self, key: str):
        return self._checked(self.checker.item, await self._call(None, "item", key=key))

    async def metadata(self, key: str):
        return self._checked(self.checker.metadata, await self._call(None, "metadata", key=key))

    async def resolve(self, key: str):
        return self._checked(self.checker.stream, await self._call("resolve", "resolve", key=key))

    def listen(self, key: str):
        """The audio of a stream that `resolve` answered with Held(). Close the generator to stop it."""
        if "live" not in self.manifest.capabilities:
            raise CallError("failed", f"{self.manifest.id} can't hold a stream")
        if not self.channel:
            raise CallError("unavailable", NOT_RUNNING)
        return self.channel.listen(key, AUDIO_TIMEOUT)


class Unable:
    """An instance that can't be started: this IceTune doesn't have its connector, or its settings no longer fit. It
    stands in for the Instance, so that what it had counts as out of reach, not as removed."""

    status, channel, starts, note, refusal = "failed", None, 0, None, None

    def __init__(self, supervisor, name: str, connector: str, manifest: Manifest | None, title: str, problem: str):
        """`manifest` is None when the connector is missing."""
        self.name, self.connector, self.manifest, self.title, self.problem = name, connector, manifest, title, problem
        self.folder = Folder(supervisor.extensions / connector)

    async def _fail(self, *_args, **_kwargs):
        raise CallError("unavailable", NOT_RUNNING)

    search = browse = item = metadata = resolve = _fail

    async def stop(self):
        pass


def line_limit():
    """Lets LOG_LINES lines a minute through."""
    window, count = 0.0, 0

    def allow(now):
        nonlocal window, count
        if now - window >= 60:
            window, count = now, 0
        count += 1
        return count <= LOG_LINES

    return allow


class Supervisor:
    def __init__(self, extensions, control=CONTROL, gateway: Gateway | None = None):
        self.gateway = gateway or Gateway()
        self.extensions, self.control = Path(extensions), control
        self.instances = {}
        self.launcher = None
        self.arrived = asyncio.Condition()
        self.used_mb = 0
        self.task = None

    async def __aenter__(self):
        self.task = asyncio.create_task(self._connect())
        return self

    async def __aexit__(self, *_):
        await asyncio.gather(*(i.stop() for i in self.instances.values()))
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        if self.launcher:
            self.launcher.close()

    async def _connect(self):
        """Keep a connection to the runner, which may start after IceTune or restart on its own."""
        attempt = 0
        while True:
            try:
                launcher = await AsyncLauncher.connect(self.control)
            except (OSError, LauncherError) as err:
                attempt += 1
                if attempt == 1:
                    logger.warning("the connector runner isn't there: %s", err)
                await asyncio.sleep(min(delay(attempt), 15))
                continue
            attempt = 0
            async with self.arrived:
                self.launcher = launcher
                self.arrived.notify_all()
            await asyncio.shield(launcher.closed)
            self.launcher = None
            logger.warning("the connector runner went away")

    async def connected(self) -> AsyncLauncher:
        async with self.arrived:
            await self.arrived.wait_for(lambda: self.launcher and not self.launcher.closed.done())
            return self.launcher

    @contextlib.contextmanager
    def room(self, memory_mb: int):
        """Hold a share of the runner's memory. If all connectors used what they may, the kernel would otherwise end
        the largest one, whoever is to blame."""
        total = self.launcher.memory_mb if self.launcher else None
        if total is not None and self.used_mb + memory_mb > (total := total - RESERVED_MB):
            raise CallError("unavailable", f"needs {memory_mb} MB, but only {max(0, total - self.used_mb)} of the "
                                           f"{total} MB for connectors are left; raise the runner's memory limit")
        self.used_mb += memory_mb
        try:
            yield
        finally:
            self.used_mb -= memory_mb

    def add(self, name: str, manifest: Manifest, values: dict | None = None, package: str | None = None) -> Instance:
        """Start an instance. Raises SettingsError when its settings don't fit the manifest."""
        if name in self.instances:
            raise ValueError(f"{name} exists")
        instance = Instance(self, name, manifest, values or {}, package)
        self.instances[name] = instance
        instance.task = asyncio.create_task(instance.run())
        return instance

    async def replace(self, name: str, manifest: Manifest, values: dict, title: str):
        """Start an instance again with other settings. It keeps its place, and is never missing meanwhile, which would
        look as if it had been removed. Raises SettingsError before anything changes."""
        old, new = self.instances.get(name), Instance(self, name, manifest, values, None)
        new.title = title
        self.instances[name] = new
        try:
            if old:
                await old.stop()
        finally:
            new.task = asyncio.create_task(new.run())

    def add_unable(self, name: str, connector: str, manifest: Manifest | None, title: str, problem: str):
        """Keep an instance in the list that can't be started until IceTune starts again."""
        self.instances[name] = Unable(self, name, connector, manifest, title, problem)

    async def remove(self, name: str):
        await self.instances.pop(name).stop()
