#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# icesuite-devkit shim: runs `icesuite pii` at the devkit version pinned in .icesuite.json.
ICESUITE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; export ICESUITE_ROOT
if command -v icesuite >/dev/null 2>&1; then exec icesuite pii "$@"; fi
v="$(sed -n 's/.*"devkit": *"\([^"]*\)".*/\1/p' "$ICESUITE_ROOT/.icesuite.json")"
exec npx -y --package="https://github.com/Stealthx3/icesuite-devkit/releases/download/v$v/icesuite-devkit-$v.tgz" icesuite pii "$@"
