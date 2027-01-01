# SPDX-License-Identifier: GPL-3.0-or-later
"""The connector's end of its private channel: answers IceTune's calls with a Connector's methods."""
import asyncio
import base64
import dataclasses
import itertools

from icetune import sdk
from icetune.runner import wire

QUESTIONS = 8  # at once, as IceTune allows; more wait
OPERATIONS = ("item", "metadata", "search", "browse", "resolve")


def plain(value):
    """Dataclasses as JSON objects, without empty fields; File, Url and Held also name their type."""
    if dataclasses.is_dataclass(value):
        out = {f.name: plain(v) for f in dataclasses.fields(value) if (v := getattr(value, f.name)) is not None}
        if isinstance(value, sdk.File | sdk.Url | sdk.Held):
            out["type"] = type(value).__name__.lower()
        return out
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    return value


class Session:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.tasks = {}  # IceTune's calls by id
        self.credits = {}  # audio pieces IceTune still takes, by call id
        self.asked = {}  # our own questions by id: the future answer, the pieces that came ahead of it, and what fails
        self.places = asyncio.Semaphore(QUESTIONS)
        self.numbers = itertools.count(1)
        self.noted = None

    def send(self, obj):
        self.writer.write(wire.message(obj))

    def log(self, text):
        self.send({"log": str(text)[:wire.TEXT]})

    def note(self, text):
        if text != self.noted:
            self.send({"note": None if text is None else str(text)[:wire.TEXT]})
            self.noted = text

    async def ask(self, what, error=sdk.NotFound, **args):
        """The answer and the pieces that came with it. The place is free only when IceTune has answered, even if the
        caller gave up before."""
        await self.places.acquire()
        number, future, pieces = next(self.numbers), asyncio.get_running_loop().create_future(), bytearray()
        self.asked[number] = future, pieces, error
        try:
            self.send({"ask": number, "what": what, "args": args})
        except BaseException:
            self.answered(number)
            raise
        return await asyncio.shield(future), pieces

    def answered(self, number):
        self.places.release()
        return self.asked.pop(number)[0]

    async def read_file(self, path):
        return base64.b64decode((await self.ask("read", path=path))[0])

    async def list_files(self, path):
        return (await self.ask("list", path=path))[0]

    async def fetch(self, method, url, headers, body):
        args = {"method": method, "url": url, "headers": headers}
        if body is not None:
            args["body"] = base64.b64encode(body).decode()
        answer, pieces = await self.ask("fetch", sdk.ConnectorError, **args)
        return sdk.Response(body=bytes(pieces), **answer)

    async def run(self, connector):
        start = asyncio.create_task(self.start(connector))
        receive = asyncio.create_task(self.receive(connector))
        try:
            await asyncio.wait([start, receive], return_when=asyncio.FIRST_COMPLETED)
            if start.done():
                start.result()
            await receive
        finally:
            for task in (start, receive, *self.tasks.values()):
                task.cancel()
            await connector.stop()

    async def start(self, connector):
        await connector.start()
        self.send({"ready": True})

    async def receive(self, connector):
        while True:
            try:
                kind, length = wire.check_header(await self.reader.readexactly(wire.HEADER.size))
                payload = await self.reader.readexactly(length)
            except (asyncio.IncompleteReadError, ConnectionError):
                return  # IceTune closed the channel
            if kind == b"B":
                if asked := self.asked.get(int.from_bytes(payload[: wire.STREAM_ID])):
                    asked[1].extend(memoryview(payload)[wire.STREAM_ID :])
                continue
            msg = wire.parse_message(payload)
            if "call" in msg:
                number = msg["id"]
                task = asyncio.create_task(self.answer(connector, number, msg["call"], msg.get("args", {})))
                self.tasks[number] = task
                task.add_done_callback(lambda _, n=number: self.tasks.pop(n, None))
            elif "cancel" in msg:
                if task := self.tasks.get(msg["cancel"]):
                    task.cancel()
            elif "more" in msg:
                if credit := self.credits.get(msg["more"]):
                    credit.release()
            elif "answer" in msg and msg["answer"] in self.asked:
                error = self.asked[msg["answer"]][2]
                future = self.answered(msg["answer"])
                if "error" in msg:
                    future.set_exception(error(msg["error"]))
                    future.exception()  # seen, even if the caller has given up
                else:
                    future.set_result(msg["result"])

    async def answer(self, connector, number, op, args):
        try:
            if op == "listen":
                await self.listen(connector, number, args["key"], args["pieces"])
                return
            if op not in OPERATIONS:
                raise NotImplementedError(op)
            reply = {"result": plain(await getattr(connector, op)(**args))}
        except sdk.ConnectorError as err:
            reply = {"error": {"kind": err.kind, "message": str(err)[:wire.TEXT], "retry_after": err.retry_after}}
        except Exception as err:
            reply = {"error": {"kind": "fault", "message": f"{type(err).__name__}: {err}"[:wire.TEXT]}}
        try:
            self.send({"id": number, **reply})
        except (wire.WireError, TypeError, ValueError) as err:
            message = f"the answer can't be sent: {err}"[:wire.TEXT]
            self.send({"id": number, "error": {"kind": "failed", "message": message}})
        await self.writer.drain()

    async def listen(self, connector, number, key, pieces):
        credit = self.credits[number] = asyncio.Semaphore(pieces)
        prefix = number.to_bytes(wire.STREAM_ID)
        audio = connector.listen(key)
        try:
            async for data in audio:
                view = memoryview(data)
                for at in range(0, len(view), wire.PIECE):
                    await credit.acquire()
                    self.writer.write(wire.frame(b"B", prefix + view[at : at + wire.PIECE]))
                    await self.writer.drain()
            self.writer.write(wire.frame(b"E", prefix))
        finally:
            del self.credits[number]
            if hasattr(audio, "aclose"):
                await audio.aclose()


def run(connector_class, channel, start) -> None:
    """Serve one instance until IceTune closes the channel. Exceptions from `start` reach the caller."""

    async def main():
        reader, writer = await asyncio.open_connection(sock=channel)
        session = Session(reader, writer)
        try:
            await session.run(connector_class(sdk.Context(start["instance"], start["settings"], session)))
        except Exception as err:
            # A ConnectorError's text is written for people.
            text = str(err) if isinstance(err, sdk.ConnectorError) and str(err) else f"{type(err).__name__}: {err}"
            session.send({"fatal": text[:wire.TEXT]})
            await writer.drain()
        finally:
            writer.close()

    asyncio.run(main())
