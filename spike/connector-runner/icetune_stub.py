# SPDX-License-Identifier: GPL-3.0-or-later
"""Stand-in for IceTune in the isolation test: a vault file and a secret in its environment (dummy values), an
"admin API" on 8080 and an "egress gateway" on 8081. Both listeners only accept and close."""
import json
import os
import socket
import threading

os.makedirs("/data", exist_ok=True)
with open("/data/vault.json", "w") as f:
    json.dump({"connector": "fixture", "token": "dummy-not-a-secret"}, f)


def listen(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    s.listen()
    while True:
        s.accept()[0].close()


for p in (8080, 8081):
    threading.Thread(target=listen, args=(p,), daemon=True).start()
threading.Event().wait()
