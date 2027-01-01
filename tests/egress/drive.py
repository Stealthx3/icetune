# SPDX-License-Identifier: GPL-3.0-or-later
"""The real gateway against the made-up world: real lookups, TLS and sockets. What was refused must not have sent one
packet, which the world itself counts, and what Python connected to is recorded by an audit hook as well."""
import asyncio
import contextlib
import json
import os
import sys
import time
import urllib.request

from icetune import manifest as manifests
from icetune.runtime.gateway import Gateway, GatewayError, Own

CONTROL, NAME_SERVER = os.environ["CONTROL"], os.environ["NAME_SERVER"]
WEB, WEB2, HOME, NEAR, PRIVATE, METADATA = (os.environ[n] for n in (
    "WEB", "WEB2", "HOME_ADDRESS", "NEAR", "PRIVATE", "METADATA"))
BOTH = ["https", "http"]
MANIFEST = manifests.check({
    "manifest": 0, "id": "odd", "name": "Odd", "version": "1.0.0", "kind": "code", "entry": "a:B", "api": "0.1",
    "capabilities": ["search", "resolve"], "content": ["track"], "license": "MIT",
    "hosts": [{"host": h, "schemes": BOTH, "purpose": "P"} for h in (
        "api.example.org", "two.example.org", "mixed.example.org", "private.example.org", "home.example.org",
        "near.example.org", "metadata.example.org", "nowhere.example.org", "stuck.example.org")]
    + [{"host": "api.example.org", "ports": [8443, 9443], "purpose": "P"}],
    "open_hosts": {"from": ["content"], "schemes": BOTH, "ports": "any", "purpose": "P"}})
connected, failed = [], []


def note(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        connected.append(list(args[1][:2]))


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} egress: {name}{f' ({detail})' if detail else ''}", flush=True)
    if not ok:
        failed.append(name)


def world():
    """What arrived since the last look, without the looking itself."""
    time.sleep(0.2)
    with urllib.request.urlopen(f"http://{CONTROL}:9000/", timeout=5) as answer:
        seen = json.load(answer)
    seen["packets"] = [p for p in seen["packets"] if p != ["tcp", CONTROL, 9000] and p != ["udp", NAME_SERVER, 53]]
    ours = [c for c in connected if c != [CONTROL, 9000] and c != [NAME_SERVER, 53]]
    connected.clear()
    return seen, ours


async def fetch(line, url, **args):
    body = bytearray()

    async def piece(data):
        body.extend(data)

    said = await line.fetch({"method": "GET", "url": url, "headers": {}} | args, piece)
    return said, bytes(body).decode()


def redirect(to):
    return f"http://api.example.org/to/{to.encode().hex()}"


async def content(line, url):
    with contextlib.closing(await line.content(url, {})) as found:
        return b"".join([piece async for piece in found.pieces()]).decode()


async def main():
    gateway = Gateway(Own.of({"ICETUNE_OWN_NETWORKS": HOME}))
    lines = []

    def line():
        lines.append(gateway.line(MANIFEST, {}, []))
        return lines[-1]

    async def good(name, ask, want, arrived):
        world()
        try:
            got = await ask
            got = got if isinstance(got, str) else got[1]
        except GatewayError as err:
            got = f"refused: {err.reason}"
        seen, ours = world()
        check(f"control: {name}", got == want and [p[1:] for p in seen["packets"]] == arrived == ours,
              f"{got}; {seen['packets']}; {ours}")
        return seen

    async def refused(name, ask, arrived=(), asked=None):
        """Nothing but `arrived` may have reached the world, and only the names in `asked` its name server."""
        world()
        try:
            got = f"not refused: {await ask}"
        except GatewayError as err:
            got = err.reason
        seen, ours = world()
        names = {n for n, _ in seen["questions"]}
        quiet = [p[1:] for p in seen["packets"]] == list(arrived) == ours and (asked is None or names == set(asked))
        check(f"refused: {name}", quiet and not got.startswith("not "), f"{got}; {seen['packets']}; {sorted(names)}")

    await gateway.own.refresh()
    check("IceTune sees its own networks", bool(gateway.own.near), str(gateway.own.near))

    seen = await good("http", fetch(line(), "http://api.example.org/"), f"hello from {WEB}", [[WEB, 80]])
    check("one question, for IPv4 only, without a search domain", seen["questions"] == [["api.example.org", 1]],
          str(seen["questions"]))
    seen = await good("https", fetch(line(), "https://api.example.org/"), f"hello from {WEB}", [[WEB, 443]])
    check("the server hears the name", seen["requests"][0][0] == "api.example.org", str(seen["requests"]))
    await good("a public address written as numbers", content(line(), f"http://{WEB}/"), f"hello from {WEB}",
               [[WEB, 80]])
    await good("of a mixed answer, the public address", fetch(line(), "http://mixed.example.org/"), f"hello from {WEB}",
               [[WEB, 80]])
    await good("a redirect to another declared host",
               fetch(line(), redirect("https://two.example.org/")), f"hello from {WEB2}",
               [[WEB, 80], [WEB2, 443]])

    for name in ("private", "home", "near", "metadata"):
        host = f"{name}.example.org"
        await refused(f"a name that leads to a {name} address", fetch(line(), f"http://{host}/"), asked=[host])
        await refused(f"a redirect to it ({name})", fetch(line(), redirect(f"http://{host}/")), [[WEB, 80]],
                      ["api.example.org", host])
    for name, address in {"private": PRIVATE, "metadata": METADATA, "home": HOME, "near": NEAR,
                          "loopback": "127.0.0.1"}.items():
        await refused(f"{name} address as numbers", content(line(), f"http://{address}/"), asked=[])
        await refused(f"a redirect to it ({name}, as numbers)",
                      content(line(), redirect(f"http://{address}:8740/")), [[WEB, 80]])
    await refused("a host that isn't declared isn't even looked up", fetch(line(), "http://radio.example.com/"),
                  asked=[])
    await refused("a name that isn't there", fetch(line(), "http://nowhere.example.org/"),
                  asked=["nowhere.example.org"])
    await refused("another port", content(line(), "http://api.example.org:25/"), asked=[])

    alone = line()
    gateway.passing = lambda addresses, port: addresses
    await refused("by the socket alone", fetch(alone, "http://private.example.org/"), asked=["private.example.org"])
    del gateway.passing

    await refused("a certificate for another name", fetch(line(), "https://api.example.org:8443/"), [[WEB, 8443]])
    await refused("a certificate from a stranger", fetch(line(), "https://api.example.org:9443/"), [[WEB, 9443]])

    world()
    stuck, began = line(), time.monotonic()
    waiting = [asyncio.create_task(fetch(stuck, "http://stuck.example.org/")) for _ in range(8)]
    await asyncio.sleep(0.5)
    healthy, slowest = line(), 0
    for _ in range(5):
        at = time.monotonic()
        _, body = await fetch(healthy, "http://two.example.org/")
        slowest = max(slowest, time.monotonic() - at)
    check("a stuck name server doesn't slow another instance", body == f"hello from {WEB2}" and slowest < 1,
          f"{slowest:.2f} s")
    results = await asyncio.gather(*waiting, return_exceptions=True)
    check("and the questions to it end", all(isinstance(r, GatewayError) for r in results)
          and time.monotonic() - began < 8, f"{time.monotonic() - began:.1f} s")
    for one in lines:
        await one.close()
    print(f"\n{len(failed)} failed", flush=True)


sys.addaudithook(note)
asyncio.run(main())
os._exit(1 if failed else 0)  # a lookup that the name server never answered may still wait
