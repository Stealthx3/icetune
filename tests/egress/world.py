# SPDX-License-Identifier: GPL-3.0-or-later
"""The whole internet and the home network, for one test: a name server, web servers, and a count of every packet that
arrives, wherever it was meant to go. It runs in a container whose only cable leads to IceTune's."""
import http.server
import json
import socket
import socketserver
import ssl
import struct
import sys
import threading

NAMES = json.loads(sys.argv[1])  # name: its addresses; an empty list is never answered
seen = {"packets": [], "questions": [], "requests": []}


def question(data):
    at, labels = 12, []
    while data[at]:
        labels.append(data[at + 1 : at + 1 + data[at]].decode())
        at += 1 + data[at]
    return ".".join(labels).lower(), struct.unpack(">H", data[at + 1 : at + 3])[0], data[12 : at + 5]


def name_server():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("0.0.0.0", 53))
        while True:
            data, caller = server.recvfrom(4096)
            name, kind, asked = question(data)
            seen["questions"].append([name, kind])
            addresses = NAMES.get(name)
            if addresses == []:
                continue
            found = [a for a in addresses or () if kind == 1]
            head = data[:2] + struct.pack(">5H", 0x8180 if addresses else 0x8183, 1, len(found), 0, 0)
            server.sendto(head + asked + b"".join(
                b"\xc0\x0c" + struct.pack(">2HIH", 1, 1, 0, 4) + socket.inet_aton(a) for a in found), caller)


def packets():
    """Every new TCP connection and every datagram that reaches this container's cable, by where it was going."""
    with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as cable:
        while True:
            data, (_, protocol, direction, *_) = cable.recvfrom(65535)
            if direction == socket.PACKET_OUTGOING or protocol == 0x0806:  # its own, and who has which address
                continue
            if protocol != 0x0800:
                if protocol == 0x86DD and data[6] in (0, 58):  # IPv6 looking for neighbours
                    continue
                seen["packets"].append(["other", hex(protocol), 0])
                continue
            start, to = (data[0] & 15) * 4, socket.inet_ntoa(data[16:20])
            port = struct.unpack(">H", data[start + 2 : start + 4])[0]
            if data[9] == 17:
                seen["packets"].append(["udp", to, port])
            elif data[9] != 6:
                seen["packets"].append(["other", to, data[9]])
            elif data[start + 13] & 0x12 == 2:
                seen["packets"].append(["tcp", to, port])


class Answers(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        address = self.connection.getsockname()
        if address[1] == 9000:  # the test itself asks
            body = json.dumps(seen).encode()
            for kept in seen.values():
                kept.clear()
        else:
            seen["requests"].append([self.headers["Host"], self.path, dict(self.headers)])
            body = b"hello from " + address[0].encode()
        self.send_response(302 if self.path.startswith("/to/") else 200)
        if self.path.startswith("/to/"):
            self.send_header("Location", bytes.fromhex(self.path[4:]).decode())
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def handle_error(self, *_):  # IceTune closes what it refuses
        pass


threading.Thread(target=name_server, daemon=True).start()
threading.Thread(target=packets, daemon=True).start()
for port, certificate in ((80, None), (8740, None), (9000, None), (443, "good"), (8443, "other"), (9443, "stranger")):
    server = Server(("0.0.0.0", port), Answers)
    if certificate:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(f"/certificates/{certificate}.pem", f"/certificates/{certificate}.key")
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
print("ready", flush=True)
threading.Event().wait()
