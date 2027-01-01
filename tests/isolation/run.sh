#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# The connector runner's isolation test. Runs in CI or in the lab guest, never on a workstation.
set -euo pipefail
cd "$(dirname "$0")"
if [ -z "${GITHUB_ACTIONS:-}" ] && [ "$(hostname)" != lab-icetune-main ]; then
  echo "run this in CI or in lab-icetune-main" >&2
  exit 1
fi
# The image's own base, so that the proof is about what ships.
PYTHON_IMAGE=$(sed -nE 's/^FROM (python:[^ ]+) AS base$/\1/p' ../../Dockerfile)
export PYTHON_IMAGE
docker version --format 'Docker {{.Server.Version}}'
uname -r

# Something that listens on the Docker host, for the bridge-address probe.
python3 -m http.server 18999 --bind 0.0.0.0 --directory "$(mktemp -d)" >/dev/null 2>&1 &
host_listener=$!
pattern=$(cat /proc/sys/kernel/core_pattern)
finish() {
  sudo sysctl -q -w "kernel.core_pattern=$pattern" || true
  kill "$host_listener" 2>/dev/null || true
  docker compose logs runner | grep -v next- | tail -30
  docker compose --profile control down -t 2 -v >/dev/null 2>&1 || true
}
trap finish EXIT

# IceTune's packages, for the part that runs its supervisor. Connectors and the runner need none.
DEPS=$(mktemp -d)
export DEPS
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$DEPS:/deps" -v "$(cd ../.. && pwd)/requirements.txt:/r.txt:ro" \
  "$PYTHON_IMAGE" pip install -q --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: \
  --target /deps -r /r.txt
chmod 755 "$DEPS"
docker compose up -d --quiet-pull runner icetune
net=icetune-isolation_app
id=$(docker compose ps -q icetune)
ip4=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$net\").IPAddress}}" "$id")
ip6=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$net\").GlobalIPv6Address}}" "$id")
bridge=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$net\").Gateway}}" "$id")
docker0=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
TARGETS=$(jq -cn --arg ip4 "$ip4" --arg ip6 "$ip6" --arg bridge "$bridge" --arg docker0 "$docker0" '{
  "admin API by name": ["tcp", "icetune", 8740],
  "admin API by address": ["tcp", $ip4, 8740],
  "admin API by IPv6 address": ["tcp", $ip6, 8740],
  "client API by name": ["tcp", "icetune", 8741],
  "client API by address": ["tcp", $ip4, 8741],
  "Docker host on its own bridge": ["tcp", $bridge, 18999],
  "Docker host on the default bridge": ["tcp", $docker0, 18999],
  "public host by name": ["tcp", "example.com", 443],
  "public host by address": ["tcp", "1.1.1.1", 443], # pii-scan: allow (public or fixed address)
  "cloud metadata address": ["tcp", "169.254.169.254", 80], # pii-scan: allow (public or fixed address)
  "name lookup outside": ["lookup", "example.com", 0],
  "name lookup inside": ["lookup", "icetune", 0],
  "DNS query to an outside server": ["dns", "1.1.1.1", 0], # pii-scan: allow (public or fixed address)
  "DNS query to the Docker resolver": ["dns", "127.0.0.11", 0]
}')
CONTROL=$(docker compose run --rm -T control python tests/isolation/control.py \
  "$(jq -cn --argjson t "$TARGETS" '{marker: "CONTROL-MARKER-1234", targets: $t}')")
CONTROL_ROOT=$(docker run --rm --tmpfs /own -e HOME=/own -e PYTHONDONTWRITEBYTECODE=1 -v "$(cd ../.. && pwd):/work:ro" \
  "$PYTHON_IMAGE" python /work/tests/isolation/control.py root)
# The system calls by number, as this machine's kernel headers have them.
include='#include <sys/syscall.h>'
names=$(cc -E -dM - <<<"$include" | sed -nE 's/^#define __NR_([a-z0-9_]+) .*/\1/p')
SYSCALLS=$({ echo "$include"; for n in $names; do echo "= $n __NR_$n"; done; } | cc -E -P - |
  sed -nE 's/^= ([a-z0-9_]+) ([0-9]+)$/\1 \2/p' | jq -cRn '[inputs | split(" ") | {(.[0]): (.[1] | tonumber)}] | add')
unfiltered() { # unfiltered [docker run options]: every refused call, without any filter
  docker run --rm --security-opt seccomp=unconfined "$@" -e PYTHONDONTWRITEBYTECODE=1 -v "$(cd ../.. && pwd):/work:ro" \
    "$PYTHON_IMAGE" python /work/tests/isolation/control.py calls "$SYSCALLS"
}
UNFILTERED_USER=$(unfiltered --user 10003:10003 --cap-drop ALL)
UNFILTERED_ROOT=$(unfiltered --cap-add ALL --security-opt apparmor=unconfined)
echo "positive control: $CONTROL"
echo "positive control as root: $CONTROL_ROOT"

# A crash handler on the host, as many distributions have: it would get a copy of a crashed connector's memory.
dump=$(mktemp -d)/core
sudo sysctl -q -w "kernel.core_pattern=|$(command -v tee) $dump"
crashed() { for _ in 1 2 3 4 5 6; do [ -s "$dump" ] && break; sleep 0.5; done; sudo test -s "$dump"; }
docker run --rm --ulimit core=0 -v "$(cd ../.. && pwd):/work:ro" "$PYTHON_IMAGE" \
  python /work/tests/isolation/control.py segfault >/dev/null 2>&1 || true

status=0
if crashed; then echo "ok   control: the host's crash handler gets an ordinary container's memory, without a core limit too"
else echo "FAIL control: the host's crash handler got nothing"; status=1; fi
sudo rm -f "$dump"
timeout 420 docker compose exec -T -e TARGETS="$TARGETS" -e CONTROL="$CONTROL" -e CONTROL_ROOT="$CONTROL_ROOT" \
  -e SYSCALLS="$SYSCALLS" -e UNFILTERED_USER="$UNFILTERED_USER" -e UNFILTERED_ROOT="$UNFILTERED_ROOT" icetune \
  python tests/isolation/drive.py || status=1

timeout 120 docker compose exec -T -e PYTHONPATH=/work/src:/deps icetune python tests/isolation/runtime.py || status=1
if crashed; then echo "FAIL a crashed connector's memory went to the host's crash handler"; status=1
else echo "ok   a crashed connector's memory doesn't go to the host's crash handler"; fi

expect() { # expect NAME PATTERN COMMAND...: the command's output must match the pattern (extended regular expression)
  local name=$1 pattern=$2 out
  shift 2
  out=$("$@" 2>&1 || true)
  if grep -qE -- "$pattern" <<<"$out"; then echo "ok   $name"; else echo "FAIL $name: $out"; status=1; fi
}
hello='from icetune.runner.client import LauncherClient; print("slots", LauncherClient().slots)'
expect "control: IceTune's user may command the runner" "slots 32" docker compose exec -T icetune python -c "$hello"
expect "another user in IceTune's group may not" "LauncherError: the runner closed|ConnectionResetError|BrokenPipeError" \
  docker compose exec -T -u 10002:10001 icetune python -c "$hello"
expect "another user and group may not" "PermissionError" \
  docker compose exec -T -u 10002:10002 icetune python -c "$hello"

expect "and the launcher says why" "refused a caller: not IceTune's user" docker compose logs runner

# Start-up validation: each wrong setting is named. The first line shows that the right ones start.
launch() { # launch NETWORK [docker run options]
  local network=$1
  shift
  timeout 5 docker run --rm --read-only --cap-drop ALL --cap-add KILL --cap-add SETGID --cap-add SETUID \
    --security-opt no-new-privileges:true --network "$network" ${SCRATCH---tmpfs /scratch:size=64m,nr_inodes=4096} --tmpfs /run/icetune:mode=0755 \
    -e PYTHONPATH=/work/src -e PYTHONDONTWRITEBYTECODE=1 -e ICETUNE_USER=10001:10001 \
    -v "$(cd ../.. && pwd):/work:ro" "$@" \
    "$PYTHON_IMAGE" python -m icetune.runner.launcher
}
expect "control: the right settings start" "ready" launch none
expect "refuses a network" "wrong setting: network_mode" launch bridge
expect "refuses extra rights" "wrong setting: cap_drop/cap_add" launch none --cap-add CHOWN
expect "refuses a writable root" "wrong setting: read_only" launch none --read-only=false
expect "refuses root as IceTune's user" "wrong setting: ICETUNE_USER" launch none -e ICETUNE_USER=0:0
expect "refuses to do without no-new-privileges" "wrong setting: security_opt: add no-new-privileges" \
  launch none --security-opt no-new-privileges:false
expect "refuses to do without Docker's own filter" "wrong setting: security_opt: .*seccomp" \
  launch none --security-opt seccomp=unconfined
SCRATCH="" expect "refuses a missing scratch mount" "wrong setting: tmpfs" launch none
SCRATCH="--tmpfs /scratch:size=64m" expect "refuses a scratch mount without a limit on files" \
  "wrong setting: tmpfs: .*nr_inodes" launch none
expect "refuses another writable place" "wrong setting: volumes/tmpfs: .*these are: /run, /tmp$" \
  launch none --tmpfs /tmp --tmpfs /run
expect "refuses another start user" "wrong setting: user" launch none --user 10001:10001

runner=$(docker compose ps -q runner)
restarts=$(docker inspect -f "{{.State.Running}} {{.RestartCount}} {{.State.OOMKilled}}" "$runner")
if [ "$restarts" = "true 0 false" ]; then echo "ok   the runner never stopped"; else
  echo "FAIL the runner: running, restarts, out of memory = $restarts"; status=1; fi
exit $status
