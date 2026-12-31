# SPDX-License-Identifier: GPL-3.0-or-later
"""Spike wire format: one frame = 1-byte kind + 4-byte big-endian length + payload.
Kinds: J (a JSON message), B (a chunk of stream bytes), E (end of stream)."""
import json
import struct

HEADER = struct.Struct(">cI")


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    return HEADER.pack(kind, len(payload)) + payload


def jframe(obj) -> bytes:
    return frame(b"J", json.dumps(obj, separators=(",", ":")).encode())


async def read_frame(reader):
    kind, n = HEADER.unpack(await reader.readexactly(HEADER.size))
    return kind, (await reader.readexactly(n) if n else b"")


def read_exactly(f, n):
    """Read n bytes, or raise EOFError. A single read() on a pipe may return fewer."""
    parts = []
    while n:
        part = f.read(n)
        if not part:
            raise EOFError
        parts.append(part)
        n -= len(part)
    return b"".join(parts)


def read_frame_sync(f):
    kind, n = HEADER.unpack(read_exactly(f, HEADER.size))
    return kind, read_exactly(f, n)
