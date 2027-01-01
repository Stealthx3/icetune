#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Builds the image and tests it with compose.yaml. Runs in CI or in the lab guest, never on a workstation. Nothing is
# pushed anywhere.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [ -z "${GITHUB_ACTIONS:-}" ] && [ "$(hostname)" != lab-icetune-main ]; then
  echo "run this in CI or in lab-icetune-main" >&2
  exit 1
fi
export ICETUNE_IMAGE=icetune:test ICETUNE_PORT=18740 ICETUNE_ADMIN_PORT=18741
ICETUNE_COMMIT=$(git rev-parse HEAD)
export ICETUNE_COMMIT
docker build --tag "$ICETUNE_IMAGE" --build-arg "ICETUNE_COMMIT=$ICETUNE_COMMIT" .
docker image inspect -f '{{.Architecture}}, {{.Size}} bytes, {{len .RootFS.Layers}} layer' "$ICETUNE_IMAGE"
finish() {
  docker compose -p icetune-image-test logs --no-color --tail 40 || true
  docker compose -p icetune-image-test down -t 2 -v >/dev/null 2>&1 || true
}
trap finish EXIT
python3 -u tests/image/check.py
