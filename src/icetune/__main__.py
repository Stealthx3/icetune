# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's commands. Without one it serves.

  python -m icetune
  python -m icetune client add NAME [--scope SCOPE ...]
  python -m icetune client list | client remove ID
  python -m icetune instance add ID CONNECTOR [--name NAME] [--set KEY=VALUE ...]
  python -m icetune instance list | instance remove ID

A change to clients counts at once, one to instances after a restart. Settings come from the environment: ICETUNE_DATA
(default /data), ICETUNE_EXTENSIONS (/extensions), ICETUNE_ADDRESS (all) and ICETUNE_PORT (8740).
"""
import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sqlite3
import sys
from pathlib import Path

from aiohttp import web

from icetune.api.server import Api, Runner
from icetune.api.store import SCOPES, Config, DataError, Register
from icetune.runner.launcher import CONTROL, INSTANCE
from icetune.runtime import settings
from icetune.runtime.supervisor import Supervisor, built_in

logger = logging.getLogger("icetune")
RETRY = 10  # seconds until a data folder that can't be used is looked at again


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
    said = None
    while not stop.is_set():
        config = None
        try:
            config = Config(data)
            return config, Register(data)
        except DataError as err:
            if config:
                config.close()
            if str(err) != said:
                said = str(err)
                logger.error("not serving: %s. Trying again every %d seconds", said, RETRY)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), RETRY)
    return None


async def serve(data: Path, extensions: Path, address: str | None, port: int, control: str = CONTROL, ready=None):
    """Serve until SIGTERM or SIGINT. `ready`, a future, gets the port."""
    stop, loop = asyncio.Event(), asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    if not (opened := await open_data(data, stop)):
        return
    config, register = opened
    try:
        async with Supervisor(extensions, control) as supervisor:
            start_instances(config, supervisor)
            runner = Runner(Api(config, register, supervisor).app(), shutdown_timeout=2)
            await runner.setup()
            try:
                site = web.TCPSite(runner, address, port)
                await site.start()
                port = runner.addresses[0][1]
                logger.info("serving on port %d", port)
                if ready:
                    ready.set_result(port)
                await stop.wait()
            finally:
                await runner.cleanup()
    finally:
        config.close()
        register.close()


def change_clients(config: Config, args):
    if args.action == "add":
        client, token = config.add_client(args.name, args.scope or ["catalogue", "stream"])
        print(f"client {client.id}. Its token is shown only now:\n{token}")
    elif args.action == "list":
        for client in config.clients():
            print(client.id, client.name, " ".join(client.scopes), sep="\t")
    elif not config.remove_client(args.id):
        sys.exit("no such client")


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
                sys.exit(f"{key}: secrets don't belong on a command line; the admin panel will take them")
            values[key] = json.loads(value) if kinds.get(key) in ("integer", "boolean") else value
        settings.resolve(manifest, values)
        config.add_instance(args.id, args.connector, args.name, values)
    elif args.action == "list":
        for it in config.instances():
            print(it.id, it.connector, it.name or "", sep="\t")
    elif not config.remove_instance(args.id):
        sys.exit("no such instance")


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
        (change_clients if args.command == "client" else change_instances)(config, args)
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
