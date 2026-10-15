#!/usr/bin/env bash
# Phase 1 SDLC demo: reflex paths, tool API, undo, forget (requires a running daemon).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ORVANE_CONFIG="${ORVANE_CONFIG:-$ROOT/config}"
export ORVANE_DATA="${ORVANE_DATA:-$ROOT/.demo-orvane-data}"

echo "== health =="
orvane health

echo "== reflex: time =="
orvane chat "what time is it"

echo "== reflex: volume (may no-op if PulseAudio is unavailable) =="
orvane chat --json "volume up" || true

echo "== direct tool: create folder =="
python - <<'PY'
import json
import os

import httpx
import keyring

from orvane_daemon.auth import load_or_create_client_token

host = os.environ.get("ORVANE_DAEMON_HOST", "127.0.0.1")
port = int(os.environ.get("ORVANE_DAEMON_PORT", "8741"))
token = load_or_create_client_token(keyring)
with httpx.Client(base_url=f"http://{host}:{port}", timeout=30) as client:
    response = client.post(
        "/v1/tool",
        headers={"Authorization": f"Bearer {token}"},
        json={"tool": "files.create_folder", "args": {"path": "Orvane Phase1 Demo"}},
    )
    response.raise_for_status()
    print(json.dumps(response.json()))
PY

echo "== undo last R0 action =="
orvane undo

SESSION="$(orvane health | python -c 'import json,sys; print(json.load(sys.stdin)["session"])')"
echo "== forget session $SESSION (demo only) =="
orvane forget "$SESSION" --json

if [[ "${ORVANE_DEMO_NL:-}" == "1" ]]; then
  echo "== optional NL (needs Ollama + config/models.yaml; may take minutes on first load) =="
  orvane chat "create a folder in my home directory called Orvane NL Demo"
  orvane undo || true
fi

echo "Demo complete."
