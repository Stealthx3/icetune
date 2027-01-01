# SPDX-License-Identifier: GPL-3.0-or-later
"""First code in a connector's own process: take the channel, read the start message, run the connector.

  python -I bootstrap.py PATH MODULE:ATTRIBUTE

PATH is the directory of this connector's own package, or empty for one that comes with IceTune. It goes after the
standard library and before the image's other packages, so a connector's pinned dependencies win. No other connector's
directory is ever added.

Descriptor 3 is the private channel to IceTune. Settings and secrets arrive in its first message, never in the
command line or the environment. The attribute is a subclass of icetune.sdk.Connector; a plain function, as the
isolation test uses, gets the channel and the start message as they are.
"""
import importlib
import os
import socket
import sys


def main() -> int:
    own, entry = sys.argv[1:3]
    site = next((i for i, p in enumerate(sys.path) if p.endswith("-packages")), len(sys.path))
    icetune = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.path[site:site] = [p for p in (icetune, own) if p and p not in sys.path]
    from icetune.runner import wire

    channel = socket.socket(fileno=3)
    start = wire.recv_message(channel)
    try:
        module, attribute = entry.split(":")
        target = getattr(importlib.import_module(module), attribute)
        if isinstance(target, type):
            from icetune.sdk import serve

            serve.run(target, channel, start)
        else:
            target(channel, start)
    except EOFError:
        return 0  # IceTune closed the channel
    except Exception as err:
        try:
            channel.sendall(wire.message({"fatal": f"{type(err).__name__}: {err}"[:wire.TEXT]}))
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
