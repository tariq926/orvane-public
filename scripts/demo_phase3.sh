#!/usr/bin/env bash
# Phase 3 demo: Orvane asks before deleting, explains why, and undo puts the file back.
#
# Starts its own daemon on a spare port, with its own data folder and a copy of config/, so your
# real data and policy are not touched. The approval asks for the code the daemon shows; type it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The Outbox holds a deleted file by renaming it into the data folder, which only works on the
# same filesystem as home (ADR 0020), so the demo's folder lives under home, not in /tmp.
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}"
mkdir -p "$CACHE"
WORK="$(mktemp -d "$CACHE/orvane-demo.XXXXXX")"
DEMO_FILE="$HOME/orvane-phase3-demo.txt"
export ORVANE_CONFIG="$WORK/config"
export ORVANE_DATA="$WORK/data"
export ORVANE_DAEMON_HOST=127.0.0.1
export ORVANE_DAEMON_PORT="${ORVANE_DEMO_PORT:-8749}"

cleanup() {
  [[ -n "${DAEMON_PID:-}" ]] && kill "$DAEMON_PID" 2>/dev/null && wait "$DAEMON_PID" 2>/dev/null
  [[ -n "${CREATED:-}" ]] && rm -f "$DEMO_FILE"
  rm -rf "$WORK"
}
trap cleanup EXIT

if [[ -e "$DEMO_FILE" ]]; then
  echo "$DEMO_FILE already exists; move it away first." >&2
  exit 1
fi

cp -r "$ROOT/config" "$ORVANE_CONFIG"
mkdir -m 700 "$ORVANE_DATA"

echo "== start a demo daemon (it audits itself before serving) =="
orvane-daemon &
DAEMON_PID=$!
for _ in $(seq 50); do
  orvane health >/dev/null 2>&1 && break
  sleep 0.2
done
orvane health

echo "== a file worth keeping =="
echo "Phase 3 demo: this file must survive." >"$DEMO_FILE"
CREATED=1
ls -l "$DEMO_FILE"

echo "== ask to delete it: Orvane previews the delete and waits =="
python - "$DEMO_FILE" <<'PY'
import json
import os
import sys

import httpx
import keyring

from orvane_daemon.auth import load_or_create_client_token

base = f"http://{os.environ['ORVANE_DAEMON_HOST']}:{os.environ['ORVANE_DAEMON_PORT']}"
token = load_or_create_client_token(keyring)
with httpx.Client(base_url=base, timeout=30) as client:
    response = client.post(
        "/v1/tool",
        headers={"Authorization": f"Bearer {token}"},
        json={"tool": "files.delete", "args": {"path": sys.argv[1]}},
    )
    response.raise_for_status()
    print(json.dumps(response.json(), indent=2))
PY
test -e "$DEMO_FILE" && echo "Still there: nothing happens without a yes."

echo "== approve it by typing (voice can never approve) =="
orvane approvals
orvane approve
test ! -e "$DEMO_FILE" && echo "Gone from home, but held in the Outbox for its countdown."

echo "== why did that happen? =="
orvane why

echo "== undo puts it back =="
orvane undo
cat "$DEMO_FILE"

echo "Demo complete."
