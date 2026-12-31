# SPDX-License-Identifier: GPL-3.0-or-later
"""Stands in for IceTune's admin (8740) and client (8741) ports: accepts and closes, on IPv4 and IPv6."""
import socket
import threading


def serve(port):
    server = socket.create_server(("::", port), family=socket.AF_INET6, dualstack_ipv6=True)
    while True:
        server.accept()[0].close()


for p in (8740, 8741):
    threading.Thread(target=serve, args=(p,), daemon=True).start()
threading.Event().wait()
