#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run the spike in the lab guest: three placements, REPEATS runs each, then the isolation check. Writes results.jsonl.
set -euo pipefail
cd "$(dirname "$0")"
REPEATS="${REPEATS:-3}"
docker compose up -d --quiet-pull
trap 'docker compose down -t 1 >/dev/null 2>&1' EXIT
: >results.jsonl
for i in $(seq "$REPEATS"); do
  for mode in inproc stdio "tcp runner 7700"; do
    docker compose exec -T icetune python bench.py $mode | tee -a results.jsonl
  done
done
# The runner must have no route out: an outside name must not resolve or connect from it.
if docker compose exec -T runner python -c 'import socket; socket.create_connection(("example.com", 80), 3)' 2>/dev/null; then
  echo '{"isolation":"FAIL: the runner reached the outside"}' | tee -a results.jsonl; exit 1
fi
echo '{"isolation":"ok: the runner has no route out"}' | tee -a results.jsonl
docker compose exec -T runner sh -c 'touch /spike/x 2>/dev/null && echo rw || echo "read-only root and code volume: ok"'
