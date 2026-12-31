#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run the spike in the lab guest (never on the host). Writes results.jsonl:
#   1. speed: three placements, REPEATS runs each (bench.py);
#   2. isolation: a hostile connector (probe.py) in each placement;
#   3. the extra hop alone: a TCP round trip IceTune -> runner, against a round trip to the outside.
set -euo pipefail
cd "$(dirname "$0")"
REPEATS="${REPEATS:-3}"
docker compose up -d --quiet-pull
trap 'docker compose down -t 1 >/dev/null 2>&1' EXIT
: >results.jsonl
for i in $(seq "$REPEATS"); do
  for mode in inproc stdio "tcp runner 7700"; do
    timeout 120 docker compose exec -T icetune python bench.py $mode | tee -a results.jsonl
  done
done
# Isolation. In-process: the probe runs inside IceTune's own process environment. Child: a separate process in
# IceTune's container started with an empty environment (the best a same-container launcher can do without
# privileges). Runner: the connector-runner container.
timeout 120 docker compose exec -T icetune python probe.py inproc localhost | tee -a results.jsonl
timeout 120 docker compose exec -T icetune env -i /usr/local/bin/python probe.py child localhost | tee -a results.jsonl
timeout 120 docker compose exec -T runner python probe.py runner icetune | tee -a results.jsonl
# The hop: TCP connect + one small round trip, median of 200, to the runner and to an outside host.
timeout 120 docker compose exec -T icetune python - <<'PY' | tee -a results.jsonl
import json, socket, statistics, time
def rtt(host, port, n=200):
    out = []
    for _ in range(n):
        t = time.perf_counter(); socket.create_connection((host, port), 5).close(); out.append(time.perf_counter() - t)
    return round(statistics.median(out) * 1e6, 1)
print(json.dumps({"hop_connect_us": {"runner": rtt("runner", 7700), "outside": rtt("example.com", 80, 20)}}))
PY
