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
docker compose "${more[@]}" up -d 2>/dev/null
id=$(docker compose "${more[@]}" ps -q icetune)
began=$(date +%s.%N); most=0; last=
for _ in $(seq 1 9000); do
  size=$(sudo du -sm "$at" | cut -f1); [ "$size" -gt "$most" ] && most=$size
  now=$(docker inspect -f '{{.State.Health.Status}} {{.RestartCount}}' "$id")
  memory=$(cat "/sys/fs/cgroup/system.slice/docker-$id.scope/memory.peak" 2>/dev/null || echo 0)
  if [ "$now" != "$last" ]; then echo "$(echo "$(date +%s.%N) - $began" | bc) s: $now"; last=$now; fi
  case $now in healthy*) break;; esac
  docker logs "$id" 2>&1 | grep -q "not serving" && break
  [ "$(echo "$(date +%s) - ${began%.*} > 900" | bc)" = 1 ] && break
  sleep 0.2
done
echo "disk $1 MB/s: at most $most MB in the data folder, $((memory / 1048576)) MB of memory"
sudo ls -l "$at"
docker compose "${more[@]}" logs -t icetune
sync; echo 3 | sudo tee /proc/sys/vm/drop_caches > /dev/null
docker logs "$id" 2>&1 | grep -q "not serving" && exit 1
docker compose "${more[@]}" stop icetune 2>/dev/null
began=$(date +%s.%N); docker compose "${more[@]}" up -d --wait icetune 2>/dev/null || true
echo "the next start: $(echo "$(date +%s.%N) - $began" | bc) s"
docker compose "${more[@]}" down -v 2>/dev/null
