#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# How long the step to tables version 3 takes with the reference set-up, and the most room it needs. $1: MB/s or 0.
set -eu
export ICETUNE_IMAGE=icetune:local COMPOSE_PROJECT_NAME=measure
more=(-f compose.yaml)
if [ "$1" != 0 ]; then
  disk=$(readlink -f "/sys/dev/block/$(findmnt -no MAJ:MIN -T /var/lib/docker | tr -d " ")")
  [ -e "$disk/partition" ] && disk=$(dirname "$disk")
  disk=$(basename "$disk"); echo "disk $disk"; test -b "/dev/$disk"
  echo "services: {icetune: {blkio_config: {device_read_bps: [{path: /dev/$disk, rate: ${1}mb}], device_write_bps: [{path: /dev/$disk, rate: ${1}mb}]}}}" > /tmp/slow.yaml
  more+=(-f /tmp/slow.yaml)
fi
docker compose "${more[@]}" down -v 2>/dev/null
docker compose "${more[@]}" run --rm --no-deps -T icetune python - 1000000 < tests/measure/fill.py
at=$(docker volume inspect -f '{{.Mountpoint}}' measure_data)
sync; echo 3 | sudo tee /proc/sys/vm/drop_caches > /dev/null
sudo ls -l "$at"
free() { sudo df --output=avail -m "$at" | tail -1; }
before=$(free); echo "before: $(sudo du -sm "$at" | cut -f1) MB in the data folder"
docker compose "${more[@]}" up -d 2>/dev/null
id=$(docker compose "${more[@]}" ps -q icetune)
if [ "${2:-}" = kill ]; then
  until docker logs "$id" 2>&1 | grep -q "changing the entries"; do sleep 0.2; done; sleep 4
  docker kill "$id"; sudo ls -l "$at"; docker compose "${more[@]}" up -d 2>/dev/null
  echo "killed, and started again"
fi
began=$(date +%s.%N); least=$before; last=; most=0
while :; do
  now=$(free); [ "$now" -lt "$least" ] && least=$now
  m=$(sudo awk '/^anon /{print int($2/1048576)}' "/sys/fs/cgroup/system.slice/docker-$id.scope/memory.stat" 2>/dev/null || echo 0)
  [ "${m:-0}" -gt "$most" ] && most=$m
  now=$(docker inspect -f '{{.State.Health.Status}} {{.RestartCount}}' "$id")
  if [ "$now" != "$last" ]; then echo "$(echo "$(date +%s.%N) - $began" | bc) s: $now"; last=$now; fi
  case $now in healthy*) break;; esac
  docker logs "$id" 2>&1 | grep -q "not serving" && break
  [ $(( $(date +%s) - ${began%.*} )) -gt 900 ] && break
  sleep 0.2
done
echo "disk $1 MB/s ${2:-}: at most $((before - least)) MB more than before, $most MB of the process's own memory, peak $(($(sudo cat "/sys/fs/cgroup/system.slice/docker-$id.scope/memory.peak") / 1048576)) MB with the cache"
echo "after: $(sudo du -sm "$at" | cut -f1) MB"; sudo ls -l "$at"
docker compose "${more[@]}" logs -t icetune | cut -d'|' -f2-
docker logs "$id" 2>&1 | grep -q "not serving" && exit 1
docker compose "${more[@]}" stop icetune 2>/dev/null
began=$(date +%s.%N); docker compose "${more[@]}" up -d --wait icetune 2>/dev/null || true
echo "the next start: $(echo "$(date +%s.%N) - $began" | bc) s"
docker compose "${more[@]}" down -v 2>/dev/null
