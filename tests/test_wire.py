# SPDX-License-Identifier: GPL-3.0-or-later
import socket

import pytest

from icetune.runner import wire


@pytest.fixture
def pair():
    a, b = socket.socketpair()
    a.settimeout(5)
    b.settimeout(5)
    yield a, b
    a.close()
    b.close()


def test_round_trip(pair):
    a, b = pair
    a.sendall(wire.message({"op": "ping"}) + wire.frame(b"B", b"x" * 1000) + wire.frame(b"E"))
    assert wire.recv_message(b) == {"op": "ping"}
    assert wire.recv_frame(b) == (b"B", b"x" * 1000)
    assert wire.recv_frame(b) == (b"E", b"")


@pytest.mark.parametrize("kind", sorted(wire.LIMITS))
def test_the_limit_itself_passes_and_one_more_byte_does_not(kind):
    limit = wire.LIMITS[kind]
    assert wire.check_header(wire.HEADER.pack(kind, limit)) == (kind, limit)
    with pytest.raises(wire.WireError):
        wire.check_header(wire.HEADER.pack(kind, limit + 1))


def test_oversized_frame_is_refused_from_its_header_alone(pair):
    a, b = pair
    a.sendall(wire.HEADER.pack(b"B", 0xFFFFFFFF))
    with pytest.raises(wire.WireError):
        wire.recv_frame(b)


@pytest.mark.parametrize("payload", [b"[1]", b"nope", b"\xff", b"[" * 100_000])
def test_bad_messages_are_refused(payload):
    with pytest.raises(wire.WireError):
        wire.parse_message(payload)


def test_unknown_kind_and_closed_channel(pair):
    a, b = pair
    a.sendall(wire.HEADER.pack(b"X", 0))
    with pytest.raises(wire.WireError):
        wire.recv_frame(b)
    a.close()
    with pytest.raises(EOFError):
        wire.recv_frame(b)
