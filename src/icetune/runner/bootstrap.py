# SPDX-License-Identifier: GPL-3.0-or-later
"""First code in a connector's own process: take the channel, read the start message, run the connector.

  python -I bootstrap.py PATHS MODULE:ATTRIBUTE

Descriptor 3 is the private channel to IceTune. Settings and secrets arrive in its first message, never in the
command line or the environment. What the attribute is called with is provisional until the connector SDK exists.
"""
import importlib
import socket
import sys


def main() -> int:
    sys.path[:0] = sys.argv[1].split(":")
    from icetune.runner import wire

    channel = socket.socket(fileno=3)
    start = wire.recv_message(channel)
    try:
        module, attribute = sys.argv[2].split(":")
        getattr(importlib.import_module(module), attribute)(channel, start)
    except EOFError:
        return 0  # IceTune closed the channel
    except Exception as err:
        try:
            channel.sendall(wire.message({"fatal": f"{type(err).__name__}: {err}"[:500]}))
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
