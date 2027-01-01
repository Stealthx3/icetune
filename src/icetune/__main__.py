# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's commands. Without one it serves.

  python -m icetune
  python -m icetune client add NAME [--scope SCOPE ...]
  python -m icetune client list | client remove ID
  python -m icetune instance add ID CONNECTOR [--name NAME] [--set KEY=VALUE ...]
  python -m icetune instance list | instance remove ID
  python -m icetune admin code            a code to sign in to the panel with, and where the panel is
  python -m icetune admin sessions | admin end-sessions

A change to clients counts at once, one to instances after a restart. Settings come from the environment: ICETUNE_DATA
(default /data), ICETUNE_EXTENSIONS (/extensions), ICETUNE_ADDRESS (all) and ICETUNE_PORT (8740). Those of the panel,
ICETUNE_ADMIN_*, are in docs/ADMIN.md; ICETUNE_OWN_NETWORKS is in docs/EGRESS.md.
"""
import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import sqlite3
import sys
import time
from pathlib import Path

from aiohttp import web

from icetune.admin.reach import PORT, Reach, ReachError
from icetune.admin.server import Panel
from icetune.admin.store import TERMINAL, Admins
from icetune.api.server import Api, Runner
from icetune.api.store import SCOPES, ChangeError, Config, DataError, Register
from icetune.runner.launcher import CONTROL, INSTANCE
from icetune.runtime import settings
from icetune.runtime.gateway import Gateway, Own
from icetune.runtime.supervisor import Supervisor, built_in

logger = logging.getLogger("icetune")
ENOUGH = 7  # seconds from the signal to the end for what is under way. Docker kills after 10
RETRY = 10  # seconds until a data folder that can't be used is looked at again
RETRY_MOST = 3600  # the wait doubles up to this while the databases can't be changed for a new version


def start_instances(config: Config, supervisor: Supervisor):
    connectors = built_in()
    for wanted in config.instances():
        manifest = connectors.get(wanted.connector)
        title = wanted.name or (manifest.name if manifest else wanted.connector)
        problem = f"there is no connector {wanted.connector}"
        if manifest:
            try:
                supervisor.add(wanted.id, manifest, wanted.settings).title = title
                continue
            except settings.SettingsError as err:
                problem = str(err)
        logger.error("%s: can't start: %s", wanted.id, problem)
        supervisor.add_unable(wanted.id, wanted.connector, manifest, title, problem)


async def open_data(data: Path, stop: asyncio.Event) -> tuple[Config, Register] | None:
    """The databases, as soon as they can be used; None when IceTune is to stop before. Ending instead would make Docker
    start the container over and over, with the reason between all the other lines."""
    said, wait = None, RETRY
    while not stop.is_set():
        config = None
        try:
            config = Config(data)
            return config, Register(data, {it.id: it.connector for it in config.instances()})
        except DataError as err:
            change = isinstance(err, ChangeError)  # each try can write as much as the databases hold
            if config:
                config.close()
            if change or str(err) != said:
                said = str(err)
                logger.error("not serving: %s. Trying again in %g seconds, or when IceTune is restarted", said, wait)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), wait)
        wait = min(2 * wait, RETRY_MOST) if change else RETRY
    return None


async def listen(stack: contextlib.AsyncExitStack, app: web.Application, address: str | None, port: int) -> int:
    runner = Runner(app, shutdown_timeout=2)
    await runner.setup()
    stack.push_async_callback(runner.cleanup)
    await web.TCPSite(runner, address, port).start()
    return runner.addresses[0][1]


async def serve(data: Path, extensions: Path, address: str | None, port: int, control: str = CONTROL, ready=None,
                admin_port: int = PORT, env=os.environ):
    """Serve until SIGTERM or SIGINT. `ready`, a future, gets the ports of the client API and the panel."""
    stop, loop = asyncio.Event(), asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    if not (opened := await open_data(data, stop)):
        return
    config, register = opened
    until = 0
    try:
        own = Own.of(env)
        if warning := own.warning():
            logger.log(logging.ERROR if own.problem else logging.INFO, "%s", warning)
        async with Supervisor(extensions, control, Gateway(own)) as supervisor:
            start_instances(config, supervisor)
            async with contextlib.AsyncExitStack() as stack:
                keeping = asyncio.create_task(own.keep())
                stack.push_async_callback(asyncio.gather, keeping, return_exceptions=True)
                stack.callback(keeping.cancel)
                panel = None  # made first: it adds its tables, which nobody else may be using by then
                try:
                    panel = Panel(config, supervisor, Reach.of(env), register).app()
                except ReachError as err:  # the music goes on without it
                    logger.error("no panel: %s", err)
                port = await listen(stack, Api(config, register, supervisor).app(), address, port)
                logger.info("serving on port %d", port)
                if panel:
                    admin_port = await listen(stack, panel, address, admin_port)
                    logger.info("the panel is on port %d", admin_port)
                if ready:
                    ready.set_result((port, admin_port))
                await stop.wait()
                until = time.monotonic() + ENOUGH
    finally:
        config.close(until)
        register.close(until)


def change_clients(config: Config, args):
    if args.action == "add":
        client, token = config.add_client(args.name, args.scope or ["catalogue", "stream"])
        Admins(config).note(TERMINAL, "added an app", f"{args.name} ({', '.join(client.scopes)})")
        print(f"client {client.id}. Its token is shown only now:\n{token}")
    elif args.action == "list":
        for client in config.clients():
            print(client.id, client.name, " ".join(client.scopes), sep="\t")
    elif not config.remove_client(args.id):
        sys.exit("no such client")
    else:
        Admins(config).note(TERMINAL, "removed an app", args.id)


def change_instances(config: Config, args):
    if args.action == "add":
        manifest = built_in().get(args.connector)
        if not manifest or not INSTANCE.fullmatch(args.id):
            sys.exit("no such connector" if INSTANCE.fullmatch(args.id) else "the id must be a-z, 0-9 and hyphens")
        kinds = {s["key"]: s["type"] for s in manifest.data.get("settings", [])}
        values = {}
        for pair in args.set or []:
            key, _, value = pair.partition("=")
            if kinds.get(key) == "secret":
                sys.exit(f"{key}: secrets don't belong on a command line; enter it on the panel")
            values[key] = json.loads(value) if kinds.get(key) in ("integer", "boolean") else value
        settings.resolve(manifest, values)
        for key in settings.hidden(manifest, values):
            sys.exit(f"{key}: this address may hold a password or key, and secrets don't belong on a command line; "
                     "enter it on the panel")
        if config.used_before(args.id, args.connector):
            print(f"{args.id} was used before with this connector: what apps saved from it works again. For another "
                  f"source, remove it and take a new id, such as {config.free_id(args.id)}.")
        config.add_instance(args.id, args.connector, args.name, values)
        Admins(config).note(TERMINAL, "added a connector", f"{args.id} ({args.connector})")
    elif args.action == "list":
        for it in config.instances():
            print(it.id, it.connector, it.name or "", sep="\t")
    elif not config.remove_instance(args.id):
        sys.exit("no such instance")
    else:
        Admins(config).note(TERMINAL, "removed a connector", args.id)


def manage_panel(config: Config, args):
    admins = Admins(config)
    if args.action == "code":
        try:
            reach = Reach.of(os.environ).told()
        except ReachError as err:
            sys.exit(f"The panel is off: {err}")
        print(f"Sign-in code, for one use within 15 minutes:\n\n  {admins.new_code(TERMINAL)}\n", *reach, sep="\n")
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", PORT), timeout=2):
            return
        print("The panel isn't running here right now. Start IceTune first.")
    elif args.action == "sessions":
        for it in admins.sessions():
            print(it.id, time.strftime("%Y-%m-%d %H:%M", time.localtime(it.used)), it.browser, sep="\t")
    else:
        print(f"{admins.end_all(TERMINAL)} ended")


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="icetune")
    commands = top.add_subparsers(dest="command")
    client = commands.add_parser("client").add_subparsers(dest="action", required=True)
    add = client.add_parser("add")
    add.add_argument("name")
    add.add_argument("--scope", action="append", choices=SCOPES)
    client.add_parser("list")
    client.add_parser("remove").add_argument("id")
    instance = commands.add_parser("instance").add_subparsers(dest="action", required=True)
    add = instance.add_parser("add")
    add.add_argument("id")
    add.add_argument("connector")
    add.add_argument("--name")
    add.add_argument("--set", action="append", metavar="KEY=VALUE")
    instance.add_parser("list")
    instance.add_parser("remove").add_argument("id")
    admin = commands.add_parser("admin").add_subparsers(dest="action", required=True)
    for action in ("code", "sessions", "end-sessions"):
        admin.add_parser(action)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    os.umask(0o077)  # the databases are nobody else's business
    data = Path(os.environ.get("ICETUNE_DATA", "/data"))
    if not args.command:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        asyncio.run(serve(data, Path(os.environ.get("ICETUNE_EXTENSIONS", "/extensions")),
                          os.environ.get("ICETUNE_ADDRESS") or None, int(os.environ.get("ICETUNE_PORT", "8740"))))
        return
    try:
        config = Config(data)
    except DataError as err:
        sys.exit(str(err))
    try:
        {"client": change_clients, "instance": change_instances, "admin": manage_panel}[args.command](config, args)
    except settings.SettingsError as err:
        sys.exit(str(err))
    except ValueError as err:
        sys.exit(f"not a fitting value: {err}")
    except sqlite3.IntegrityError:
        sys.exit("that id is taken")
    finally:
        config.close()


if __name__ == "__main__":
    main()
