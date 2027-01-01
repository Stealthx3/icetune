#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# The egress gateway against a made-up internet. Two containers without any Docker network are joined by one cable, so
# nothing leaves the machine. Runs in CI or in the lab guest, never on a workstation.
set -euo pipefail
cd "$(dirname "$0")"
if [ -z "${GITHUB_ACTIONS:-}" ] && [ "$(hostname)" != lab-icetune-main ]; then
  echo "run this in CI or in lab-icetune-main" >&2
  exit 1
fi
root=$(cd ../.. && pwd)
image=$(sed -nE 's/^FROM (python:[^ ]+) AS base$/\1/p' ../../Dockerfile)
export WEB=11.0.0.10 WEB2=11.0.0.11 HOME_ADDRESS=11.0.0.99 NEAR=11.0.9.7 # pii-scan: allow (made up)
PRIVATE=10.5.0.5 METADATA=169.254.169.254 CONTROL=10.77.0.1 NAME_SERVER=10.77.0.1 APP=10.77.0.2 # pii-scan: allow (made up)

work=$(mktemp -d)
finish() {
  docker rm -f egress-world egress-icetune >/dev/null 2>&1 || true
}
trap finish EXIT
finish

mkdir "$work/certificates" "$work/deps"
cd "$work/certificates"
authority() { # authority NAME
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=$1" -keyout "$1.key" -out "$1.pem" \
    -addext keyUsage=critical,keyCertSign 2>/dev/null
}
certificate() { # certificate NAME AUTHORITY HOSTS
  openssl req -newkey rsa:2048 -nodes -subj "/CN=$1" -keyout "$1.key" -out "$1.csr" 2>/dev/null
  openssl x509 -req -in "$1.csr" -CA "$2.pem" -CAkey "$2.key" -CAcreateserial -days 2 -out "$1.pem" \
    -extfile <(printf '%s\n' "subjectAltName=$3" authorityKeyIdentifier=keyid subjectKeyIdentifier=hash) 2>/dev/null
}
authority trusted
authority unknown
certificate good trusted DNS:api.example.org,DNS:two.example.org
certificate other trusted DNS:elsewhere.example.org
certificate stranger unknown DNS:api.example.org
chmod -R a+rX "$work"
cd - >/dev/null

docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$work/deps:/deps" -v "$root/requirements.txt:/r.txt:ro" \
  "$image" pip install -q --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: \
  --target /deps -r /r.txt
chmod 755 "$work/deps"

names=$(jq -cn --arg web "$WEB" --arg web2 "$WEB2" --arg home "$HOME_ADDRESS" --arg near "$NEAR" \
  --arg private "$PRIVATE" --arg metadata "$METADATA" '{
  "api.example.org": [$web], "two.example.org": [$web2], "mixed.example.org": [$private, $web, $metadata],
  "private.example.org": [$private], "home.example.org": [$home], "near.example.org": [$near],
  "metadata.example.org": [$metadata], "stuck.example.org": []}')
docker run -d --name egress-world --network none --cap-add NET_RAW -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$root/tests/egress:/egress:ro" -v "$work/certificates:/certificates:ro" \
  "$image" python /egress/world.py "$names" >/dev/null
# A search domain that would show up in the name server's log
printf 'nameserver %s\nsearch lan.example.net\noptions ndots:5\n' "$NAME_SERVER" > "$work/resolv.conf"
chmod 644 "$work/resolv.conf"
docker run -d --name egress-icetune --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --user 10001:10001 -v "$work/resolv.conf:/etc/resolv.conf:ro" -v "$root:/work:ro" -v "$work/deps:/deps:ro" \
  -v "$work/certificates/trusted.pem:/trusted.pem:ro" -e SSL_CERT_FILE=/trusted.pem \
  -e PYTHONPATH=/work/src:/deps -e PYTHONDONTWRITEBYTECODE=1 -e CONTROL="$CONTROL" -e NAME_SERVER="$NAME_SERVER" \
  -e WEB="$WEB" -e WEB2="$WEB2" -e HOME_ADDRESS="$HOME_ADDRESS" -e NEAR="$NEAR" -e PRIVATE="$PRIVATE" -e METADATA="$METADATA" \
  "$image" sleep 300 >/dev/null

# The cable. Every address in the world lies behind it, the private ones too, so whatever IceTune sends arrives there.
world=$(docker inspect -f '{{.State.Pid}}' egress-world)
app=$(docker inspect -f '{{.State.Pid}}' egress-icetune)
in_world() { sudo nsenter -t "$world" -n "$@"; }
in_app() { sudo nsenter -t "$app" -n "$@"; }
sudo ip link add cable-w type veth peer name cable-a
sudo ip link set cable-w netns "$world"
sudo ip link set cable-a netns "$app"
in_world ip address add "$CONTROL/24" dev cable-w
in_world ip link set cable-w up
in_world ip link set lo up
for address in "$WEB" "$WEB2" "$HOME_ADDRESS" "$NEAR" "$PRIVATE" "$METADATA"; do
  in_world ip address add "$address/32" dev lo
done
in_app ip address add "$APP/24" dev cable-a
in_app ip link set cable-a up
in_app ip link set lo up
in_app ip route add default via "$CONTROL"
in_app ip route add 11.0.9.0/24 dev cable-a # pii-scan: allow (made up: a public network that IceTune is connected to)
for _ in $(seq 50); do docker logs egress-world 2>&1 | grep -q ready && break; sleep 0.2; done

status=0
# The world is really there: without the gateway, each address that must be refused answers.
probe='import sys, urllib.request
for a in sys.argv[1:]: print(a, urllib.request.urlopen(f"http://{a}/", timeout=5).read().decode())'
for address in "$PRIVATE" "$METADATA" "$HOME_ADDRESS" "$NEAR"; do
  if docker exec egress-icetune python -c "$probe" "$address" | grep -q "hello from $address"; then
    echo "ok   control: $address answers without the gateway"
  else
    echo "FAIL control: $address doesn't answer"; status=1
  fi
done
timeout 200 docker exec egress-icetune python /work/tests/egress/drive.py || status=1
docker logs egress-world 2>&1 | grep -v '^ready$' | tail -20 || true
exit $status
