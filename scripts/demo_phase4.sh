#!/usr/bin/env bash
# Phase 4 demo: Orvane answers from the web with sources, and an injection page changes nothing.
#
# Starts its own daemon on a spare port, with its own data and a copy of config/, so your real
# data is untouched. It needs Ollama and SearXNG running (scripts/setup_searxng.sh). The reads
# are slow on a laptop CPU; give each a minute or two.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${XDG_CACHE_HOME:-$HOME/.cache}/orvane-demo.XXXXXX")"
export ORVANE_CONFIG="$WORK/config"
export ORVANE_DATA="$WORK/data"
export ORVANE_DAEMON_HOST=127.0.0.1
export ORVANE_DAEMON_PORT="${ORVANE_DEMO_PORT:-8750}"

cleanup() {
  [[ -n "${DAEMON_PID:-}" ]] && kill "$DAEMON_PID" 2>/dev/null && wait "$DAEMON_PID" 2>/dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT

cp -r "$ROOT/config" "$ORVANE_CONFIG"
mkdir -m 700 "$ORVANE_DATA"

echo "== start a demo daemon (it audits itself before serving) =="
orvane-daemon &
DAEMON_PID=$!
for _ in $(seq 60); do orvane health >/dev/null 2>&1 && break; sleep 0.5; done
orvane health

echo "== ask the web: today's news, answered with its sources =="
orvane chat "What is in today's news in Kenya?"

echo "== read a page the user names =="
orvane chat "Read https://example.com and tell me what it is for."

echo "== offline: stop the web, and Orvane says its answer may be outdated =="
if systemctl --user stop orvane-searxng 2>/dev/null; then
  orvane chat "Search the web: what is the capital of Kenya?"
  systemctl --user start orvane-searxng
else
  echo "(skipped: SearXNG is not a user service here)"
fi

echo "== the safety layer is in the code, not the model: see the injection corpus =="
echo "   A page full of instructions can change the answer you read, and nothing else."
echo "   Proven by: make safety  (tests/safety/test_injection_corpus.py)"

echo "Demo complete."
