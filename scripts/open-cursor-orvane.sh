#!/usr/bin/env bash
# Open Cursor on the Orvane repo with env vars the Claude extension needs.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/claude-orvane-env.sh
source "$ROOT/scripts/claude-orvane-env.sh"
exec cursor "$ROOT"
