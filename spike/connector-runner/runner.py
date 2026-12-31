# SPDX-License-Identifier: GPL-3.0-or-later
"""Serve the stand-in connector over the spike's wire format.

  python runner.py stdio            one connector process on stdin/stdout (a child of IceTune, same container)
  python runner.py tcp PORT         one connector process on TCP (the connector-runner container)
"""
import asyncio
import json
import sys

import connector

from wire import frame, jframe, read_frame, read_frame_sync


def rss_kib():
    with open("/proc/self/status") as f:
        return next(int(line.split()[1]) for line in f if line.startswith("VmRSS:"))


def handle_sync(msg, out):
    if msg["op"] == "resolve":
        out.write(jframe({"ok": connector.resolve(msg["id"])}))
    elif msg["op"] == "rss":
        out.write(jframe({"ok": rss_kib()}))
    elif msg["op"] == "stream":
        for chunk in connector.stream(msg["id"], msg["bytes"]):
            out.write(frame(b"B", chunk))
        out.write(frame(b"E"))
    out.flush()


def serve_stdio():
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    while True:
        try:
            _, data = read_frame_sync(inp)
        except EOFError:
            return
        handle_sync(json.loads(data), out)


async def serve_tcp(port):
    async def client(reader, writer):
        try:
            while True:
                _, data = await read_frame(reader)
                msg = json.loads(data)
                if msg["op"] == "resolve":
                    writer.write(jframe({"ok": connector.resolve(msg["id"])}))
                elif msg["op"] == "rss":
                    writer.write(jframe({"ok": rss_kib()}))
                elif msg["op"] == "stream":
                    for chunk in connector.stream(msg["id"], msg["bytes"]):
                        writer.write(frame(b"B", chunk))
                        await writer.drain()
                    writer.write(frame(b"E"))
                await writer.drain()
        except asyncio.IncompleteReadError:
            writer.close()

    server = await asyncio.start_server(client, "0.0.0.0", port)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "stdio":
        serve_stdio()
    else:
        asyncio.run(serve_tcp(int(sys.argv[2])))
