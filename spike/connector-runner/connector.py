# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in code connector: resolve() returns a small item, stream() yields bytes as a source would."""
import os

CHUNK = 64 * 1024
_BLOCK = os.urandom(CHUNK)


def resolve(item_id: str) -> dict:
    return {"id": item_id, "url": f"fixture://{item_id}", "format": "flac", "bitrate": 1411, "duration": 192.5,
            "tags": {"title": f"Track {item_id}", "artist": "Fixture Artist", "isrc": "XX0000000000"}}


def stream(item_id: str, total: int):
    sent = 0
    while sent < total:
        n = min(CHUNK, total - sent)
        yield _BLOCK[:n]
        sent += n
