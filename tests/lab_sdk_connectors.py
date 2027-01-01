# SPDX-License-Identifier: GPL-3.0-or-later
"""Connectors written with the SDK that misbehave in ways a test asks for. Standard library only: the isolation test
runs them in the real runner."""
import asyncio
import os

from icetune import sdk

ITEM = sdk.Item("one", "track", "One", playable=True)


class Odd(sdk.Connector):
    """`search` does what its query names; `resolve` answers with the key as a URL."""

    async def start(self):
        if self.context.settings.get("mode") == "never ready":
            await asyncio.sleep(3600)
        if self.context.settings.get("mode") == "fails to start":
            raise sdk.ConnectorError(f"no luck with {self.context.settings['token']}")

    async def search(self, query, kinds, limit, cursor):
        match query:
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
            case "escape":
                await self.context.read_file("../other/secret.txt")
            case "huge answer":
                return sdk.Page([sdk.Item("x", "track", "x" * 2_000_000)])
            case "too many questions":
                await asyncio.gather(*(self.context.read_file("none") for _ in range(50)))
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
        if key == "silent":
            await asyncio.sleep(3600)
        if key == "flood":  # ignores IceTune's pace
            for _ in range(100):
                self.context._session.writer.write(b"B\0\0\0\x05" + next(iter(
                    self.context._session.credits)).to_bytes(4) + b"x")
            await asyncio.sleep(3600)
        for n in range(20):
            yield bytes([n]) * 300_000
