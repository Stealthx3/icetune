# SPDX-License-Identifier: GPL-3.0-or-later
"""No test talks to anything but this machine, whichever library tries."""
import sys


def stay_here(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError(f"a test wanted to connect to {args[1]}")
    if event == "socket.getaddrinfo" and args[0] not in (None, "", "127.0.0.1", "::1", "localhost", "0.0.0.0", "::"):
        raise RuntimeError(f"a test wanted to look up {args[0]}")


sys.addaudithook(stay_here)
