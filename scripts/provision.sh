#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Provision the IceTune lab guest (Debian 13): Docker with Compose and Python 3 with venv. Idempotent; runs in the
# guest only (scripts/lab.sh run 'bash scripts/provision.sh'), never on the host.
set -euo pipefail
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  docker.io docker-compose ca-certificates curl python3 python3-venv python3-pip jq
sudo usermod -aG docker "$USER"
sudo systemctl enable --now docker
docker --version; python3 --version
