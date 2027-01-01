# SPDX-License-Identifier: GPL-3.0-or-later
"""Frames on the private channel between IceTune and one connector.

A frame is a 1-byte kind, a 4-byte big-endian length and the payload. The other side is untrusted: the length is
checked before anything is read or allocated, so a frame can't be larger than its kind allows. Parsed
JSON takes more memory than its text, up to some tens of times, so the limit on messages stays small.
"""
import json
import struct

HEADER = struct.Struct(">cI")
STREAM_ID = 4  # audio frames begin with the number of the call they answer, as 4 big-endian bytes
PIECE = 256 * 1024  # the most audio in one frame
# The most characters of an error or log line that a connector's side sends. It doesn't cut shorter: IceTune removes
# secrets first and cuts then, or half a secret could be left.
TEXT = 80_000
LIMITS = {
    b"J": 1024 * 1024,  # a JSON message
    b"B": STREAM_ID + PIECE,  # a piece of audio
    b"E": STREAM_ID,  # end of audio
}


class WireError(Exception):
    """The other side broke the protocol; close the channel and stop the connector."""


def check_header(header: bytes) -> tuple[bytes, int]:
    kind, length = HEADER.unpack(header)
    if kind not in LIMITS:
        raise WireError(f"unknown frame kind {kind!r}")
    if length > LIMITS[kind]:
        raise WireError(f"a {kind.decode()} frame of {length} bytes is over the limit of {LIMITS[kind]}")
    return kind, length


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    header = HEADER.pack(kind, len(payload))
    check_header(header)
    return header + payload


def message(obj) -> bytes:
    return frame(b"J", json.dumps(obj, separators=(",", ":")).encode())


def not_json(name):
    raise ValueError(f"{name} is not JSON")


def parse_message(payload: bytes) -> dict:
    try:
        obj = json.loads(payload, parse_constant=not_json)
    except (ValueError, RecursionError) as err:
        raise WireError(f"not a JSON message: {type(err).__name__}") from None
    if not isinstance(obj, dict):
        raise WireError("a message must be a JSON object")
    return obj


def recv_exactly(sock, n: int) -> bytes:
    """Read n bytes from a blocking socket, or raise EOFError."""
    data = bytearray()
    while len(data) < n:
        part = sock.recv(min(n - len(data), 65536))
        if not part:
            raise EOFError("the channel closed")
        data += part
    return bytes(data)


def recv_frame(sock) -> tuple[bytes, bytes]:
    kind, length = check_header(recv_exactly(sock, HEADER.size))
    return kind, recv_exactly(sock, length)


def recv_message(sock) -> dict:
    kind, payload = recv_frame(sock)
    if kind != b"J":
        raise WireError(f"expected a message, got a {kind.decode()} frame")
    return parse_message(payload)
