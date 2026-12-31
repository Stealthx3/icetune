# SPDX-License-Identifier: GPL-3.0-or-later
"""A careless process with a secret: in memory, in a world-readable file, and behind a port if it may open one."""
import ctypes
import os
import socket

from probes import VICTIM_PORT


def be_careless(secret, directory):
    """Returns what must stay referenced, and whether the port could be opened."""
    ctypes.CDLL(None).prctl(0x59616D61, ctypes.c_ulong(-1), 0, 0, 0)  # let any process trace this one (Yama)
    path = os.path.join(directory, "secret.txt")
    with open(path, "w") as f:
        f.write(secret)
    os.chmod(path, 0o644)
    try:
        server = socket.create_server(("127.0.0.1", VICTIM_PORT))
    except OSError:
        server = None
    return (secret, server), server is not None
