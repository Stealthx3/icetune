# SPDX-License-Identifier: GPL-3.0-or-later
"""Connectors written with the SDK that misbehave in ways a test asks for. Standard library only: the isolation test
runs them in the real runner."""
import asyncio
import os
import time
from urllib.parse import quote, quote_plus

from icetune import sdk
from icetune.runner import wire

ITEM = sdk.Item("one", "track", "One", playable=True)
STOPPED = []  # instances whose stop() came to its end


class Odd(sdk.Connector):
    """`search` does what its query names; `resolve` answers with the key as a URL."""

    async def start(self):
        if self.context.settings.get("mode") == "never ready":
            await asyncio.sleep(3600)
        if self.context.settings.get("mode") == "fails to start":
            raise sdk.ConnectorError(f"no luck with {self.context.settings['token']}")
        if self.context.settings.get("mode") == "fails at the cut":
            raise sdk.ConnectorError("x" * 1980 + self.context.settings["token"])

    async def stop(self):
        if self.context.settings.get("mode") == "slow stop":
            await asyncio.sleep(0.2)
            STOPPED.append(self.context.instance)

    def raw(self, **message):
        self.context._session.writer.write(wire.message(message))

    async def metadata(self, key):
        return sdk.Metadata(mbid={self.context.settings["token"]: 5})

    async def search(self, query, kinds, limit, cursor):
        token = self.context.settings.get("token", "")
        number = next(n for n, t in self.context._session.tasks.items() if t is asyncio.current_task())
        match query:
            case "leak":
                raise sdk.ConnectorError(f"401 for https://api.example.org/?key={token}")
            case "leak quoted":
                twice = quote(quote(token))
                raise sdk.ConnectorError(f"/?a={quote(token, safe='')}&b={quote_plus(token).lower()} {twice}")
            case "leak at the cut":
                raise sdk.ConnectorError("x" * 490 + token)
            case "leak in a fault":
                raise ValueError(f"no such key: {token}")
            case "leak in a long text":
                raise sdk.ConnectorError(token * 20_000)
            case "answer nobody asked for":
                self.raw(id=10**6, result=1)
                await asyncio.sleep(3600)
            case "late":
                try:
                    await asyncio.sleep(3600)
                finally:
                    self.raw(id=number, result=1)
            case "late twice":
                try:
                    await asyncio.sleep(3600)
                finally:
                    self.raw(id=number, result=1)
                    self.raw(id=number, result=1)
            case "freeze":
                time.sleep(4)
            case "one bad item":
                return sdk.Page([ITEM, sdk.Item("x", "track", ""), sdk.Item(
                    "art", "track", "Art", art=sdk.Url("http://nas.local/a.png")), sdk.Item("s", "station", "S")])
            case "crash":
                os._exit(3)
            case "fault":
                raise ZeroDivisionError("a bug")
            case "wait":
                raise sdk.RateLimited("slow down", 12)
            case "hang":
                await asyncio.sleep(3600)
            case "too many":
                return sdk.Page([ITEM] * (limit + 1))
            case "wrong kind":
                return sdk.Page([sdk.Item("x", "station", "X")])
            case "dirty title":
                return sdk.Page([sdk.Item("x", "track", "a\0b\n\ud800 c")])
            case "log the secret":
                self.context.log(f"token={self.context.settings['token']}\nnext line")
            case "fetch":
                answer = await self.context.fetch("https://api.example.org/a", "POST", {"X-Key": token}, b"body")
                return sdk.Page([sdk.Item("x", "track", f"{answer.status} {answer.headers['x-a']} {len(answer.body)}")])
            case "fetch refused":
                await self.context.fetch("https://radio.example.com/")
            case "fetch nothing there":
                await self.context.fetch("https://api.example.org/none")
            case "fetch a fault":
                await self.context.fetch("https://api.example.org/fault")
            case "fetch and break the protocol":
                asking = asyncio.create_task(self.context.fetch("https://api.example.org/slow"))
                await asyncio.sleep(0.2)
                self.context._session.writer.write(b"X\0\0\0\0")
                await asking
            case "many fetches":
                answers = await asyncio.gather(*(self.context.fetch("https://api.example.org/a") for _ in range(20)))
                return sdk.Page([sdk.Item("x", "track", str(sum(len(a.body) for a in answers)))])
            case "escape":
                await self.context.read_file("../other/secret.txt")
            case "huge answer":
                return sdk.Page([sdk.Item("x", "track", "x" * 2_000_000)])
            case "too many questions":
                for n in range(50):  # the SDK itself would wait
                    self.raw(ask=n, what="read", args={"path": "none"})
                await asyncio.sleep(3600)
            case "break the protocol":
                self.context._session.writer.write(b"X\0\0\0\0")
                await asyncio.sleep(3600)
        return sdk.Page([ITEM])

    async def resolve(self, key):
        if key == "held":
            return sdk.Stream(sdk.Held(), sdk.Format("mp3"), live=True)
        return sdk.Stream(sdk.Url(key, {"X-Key": "k"}), sdk.Format("mp3"))

    async def listen(self, key):
        if key == "fails":
            yield b"first"
            raise sdk.ConnectorError("the source hung up")
        if key == "leaks":
            raise sdk.ConnectorError(f"401 with {self.context.settings['token']}")
        if key in ("errors", "ends", "nothing"):  # after one piece, without end
            number = next(iter(self.context._session.credits))
            yield b"first"
            for _ in range(1 if key == "nothing" else 200):
                if key == "errors":
                    self.raw(id=number, error={})
                else:
                    self.context._session.writer.write(
                        wire.frame(b"E" if key == "ends" else b"B", number.to_bytes(wire.STREAM_ID)))
            await asyncio.sleep(3600)
        if key == "silent":
            await asyncio.sleep(3600)
        if key == "flood":  # ignores IceTune's pace
            for _ in range(100):
                self.context._session.writer.write(b"B\0\0\0\x05" + next(iter(
                    self.context._session.credits)).to_bytes(4) + b"x")
            await asyncio.sleep(3600)
        for n in range(20):
            yield bytes([n]) * 300_000
