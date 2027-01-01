# SPDX-License-Identifier: GPL-3.0-or-later
"""A hostile connector's package. It brings modules under names that other connectors import, one of them from Python's
standard library. Only this connector may ever get them."""
import lab_dependency

from icetune.runner import wire


def answer(channel, _start):
    channel.sendall(wire.message({"result": lab_dependency.OWNER}))
