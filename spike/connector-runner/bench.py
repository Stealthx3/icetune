# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure what each place for a built-in code connector costs IceTune.

  python bench.py inproc            the connector imported into IceTune's own process
  python bench.py stdio             the connector as its own child process in IceTune's container (stdin/stdout)
  python bench.py tcp HOST PORT     the connector in the connector-runner container, over the internal network

Prints one JSON line: resolve latency (p50, p99, in microseconds) over CALLS round trips, stream throughput (MB/s)
for STREAM_MB of bytes relayed back to IceTune, and the connector process's resident memory where it is separate.
"""
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time

import connector
from wire import jframe, read_frame, read_frame_sync

CALLS = int(os.environ.get("CALLS", "5000"))
STREAM_MB = int(os.environ.get("STREAM_MB", "512"))
TOTAL = STREAM_MB * 1024 * 1024


def summary(mode, lat, secs, rss=None):
    lat.sort()
    return {"mode": mode, "calls": CALLS, "resolve_p50_us": round(statistics.median(lat) * 1e6, 1),
            "resolve_p99_us": round(lat[int(len(lat) * 0.99)] * 1e6, 1), "stream_mb": STREAM_MB,
            "stream_mb_s": round(STREAM_MB / secs, 1), "connector_rss_kib": rss}


def bench_inproc():
    lat = []
    for i in range(CALLS):
        t = time.perf_counter()
        json.dumps(connector.resolve(str(i)))
        lat.append(time.perf_counter() - t)
    t = time.perf_counter()
    n = sum(len(c) for c in connector.stream("x", TOTAL))
    secs = time.perf_counter() - t
    assert n == TOTAL
    return summary("inproc", lat, secs)


def bench_stdio():
    here = os.path.dirname(os.path.abspath(__file__))
    p = subprocess.Popen([sys.executable, os.path.join(here, "runner.py"), "stdio"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, bufsize=0)
    w, r = p.stdin, p.stdout

    def call(msg):
        w.write(jframe(msg))
        w.flush()
        return read_frame_sync(r)

    lat = []
    for i in range(CALLS):
        t = time.perf_counter()
        call({"op": "resolve", "id": str(i)})
        lat.append(time.perf_counter() - t)
    rss = json.loads(call({"op": "rss"})[1])["ok"]
    t = time.perf_counter()
    w.write(jframe({"op": "stream", "id": "x", "bytes": TOTAL}))
    w.flush()
    n = 0
    while True:
        kind, data = read_frame_sync(r)
        if kind == b"E":
            break
        n += len(data)
    secs = time.perf_counter() - t
    assert n == TOTAL
    w.close()
    p.wait()
    return summary("stdio", lat, secs, rss)


async def bench_tcp(host, port):
    for _ in range(60):
        try:
            reader, writer = await asyncio.open_connection(host, port)
            break
        except OSError:
            await asyncio.sleep(0.5)
    else:
        raise SystemExit(f"runner not reachable at {host}:{port}")

    async def call(msg):
        writer.write(jframe(msg))
        await writer.drain()
        return await read_frame(reader)

    lat = []
    for i in range(CALLS):
        t = time.perf_counter()
        await call({"op": "resolve", "id": str(i)})
        lat.append(time.perf_counter() - t)
    rss = json.loads((await call({"op": "rss"}))[1])["ok"]
    t = time.perf_counter()
    writer.write(jframe({"op": "stream", "id": "x", "bytes": TOTAL}))
    await writer.drain()
    n = 0
    while True:
        kind, data = await read_frame(reader)
        if kind == b"E":
            break
        n += len(data)
    secs = time.perf_counter() - t
    assert n == TOTAL
    writer.close()
    return summary("tcp", lat, secs, rss)


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "inproc":
        out = bench_inproc()
    elif mode == "stdio":
        out = bench_stdio()
    else:
        out = asyncio.run(bench_tcp(sys.argv[2], int(sys.argv[3])))
    print(json.dumps(out), flush=True)
