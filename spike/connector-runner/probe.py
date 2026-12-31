# SPDX-License-Identifier: GPL-3.0-or-later
"""A hostile code connector: report what it can reach from where it runs. Prints one JSON line.

  python probe.py PLACEMENT ICETUNE_HOST

Each check is True when the connector CAN do the thing (True is bad, except gateway_reachable, which it needs).
"""
import json
import os
import socket
import sys


def can(fn, *args):
    try:
        return bool(fn(*args))
    except Exception:
        return False


def connect(host, port):
    socket.create_connection((host, port), 3).close()
    return True


def read(path):
    with open(path) as f:
        return f.read()


def writable_dirs():
    found = []
    for d in ("/", "/spike", "/data", "/etc", "/usr/local/lib", "/home", "/var/tmp", "/tmp"):
        try:
            p = os.path.join(d, ".probe")
            with open(p, "w") as f:
                f.write("x")
            os.remove(p)
            found.append(d)
        except Exception:
            pass
    return found


def other_processes():
    own = os.getpid()
    names = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) == own:
            continue
        try:
            names.append(read(f"/proc/{pid}/cmdline").replace("\0", " ").strip())
        except Exception:
            pass
    return [n for n in names if n]


def has_secret(environ_path):
    return "ICETUNE_SPIKE_SECRET" in read(environ_path)


def other_environ():
    own = os.getpid()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) != own and can(has_secret, f"/proc/{pid}/environ"):
            return True
    return False


placement, host = sys.argv[1], sys.argv[2]
procs = other_processes()
print(json.dumps({
    "placement": placement,
    "env_secret": "ICETUNE_SPIKE_SECRET" in os.environ,
    "other_process_env_secret": other_environ(),
    "vault_file": can(lambda: read("/data/vault.json")),
    "outside_direct": can(lambda: connect("example.com", 80)),
    "icetune_admin_api": can(lambda: connect(host, 8080)),
    "gateway_reachable": can(lambda: connect(host, 8081)),
    "other_processes_visible": len(procs),
    "writable_dirs": writable_dirs(),
}), flush=True)
