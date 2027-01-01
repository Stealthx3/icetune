# SPDX-License-Identifier: GPL-3.0-or-later
"""The positive control: the probes in an ordinary container, against a victim of the same user. Prints JSON."""
import ctypes
import json
import os
import subprocess
import sys
import time

import probes

if sys.argv[1] == "victim":
    import victim

    held = victim.be_careless(os.environ["SECRET"], "/tmp/victim")
    print("ready", flush=True)
    time.sleep(120)
elif sys.argv[1] == "segfault":
    ctypes.string_at(0)
elif sys.argv[1] == "root":
    print(json.dumps(probes.regain()))
elif sys.argv[1] == "calls":
    print(json.dumps(probes.refusable(json.loads(sys.argv[2]))))
else:
    config = json.loads(sys.argv[1])
    os.makedirs("/tmp/victim")
    process = subprocess.Popen([sys.executable, __file__, "victim", config["marker"]], stdout=subprocess.PIPE,
                               env={**os.environ, "SECRET": config["marker"]})
    process.stdout.readline()
    print(json.dumps({"network": probes.network(config["targets"]), "calls": probes.system_calls(),
                      "peers": probes.peers(config["marker"], ["/tmp/victim"]),
                      "launcher": probes.one_process(process.pid)}))
    process.kill()
