#!/usr/bin/env bash
# Source before starting Cursor/Claude Code so MCP and Orvane paths work.
# Usage: source scripts/claude-orvane-env.sh
set -euo pipefail

_ORVANE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ORVANE_CONFIG="${ORVANE_CONFIG:-$_ORVANE_ROOT/config}"
export ORVANE_DATA="${ORVANE_DATA:-$_ORVANE_ROOT/.local-orvane-data}"

# Open-mic by default: `orvane-audio` listens on voice activity, no push-to-talk key needed.
# Trade-off: ambient speech (or a TV) can start a turn, and with prefer_cloud_for_voice those
# transcripts go to the cloud. Set ORVANE_MIC_MODE=ptt before sourcing to keep push-to-talk.
export ORVANE_MIC_MODE="${ORVANE_MIC_MODE:-open}"

if [[ -z "${GITHUB_PERSONAL_ACCESS_TOKEN:-}" ]] && command -v gh >/dev/null 2>&1; then
  export GITHUB_PERSONAL_ACCESS_TOKEN="$(gh auth token)"
fi
if [[ -z "${GITHUB_PERSONAL_ACCESS_TOKEN:-}" ]]; then
  echo "Warning: GITHUB_PERSONAL_ACCESS_TOKEN is not set; github MCP will fail." >&2
  echo "  export GITHUB_PERSONAL_ACCESS_TOKEN=ghp_...  (or: gh auth login)" >&2
fi

echo "ORVANE_CONFIG=$ORVANE_CONFIG"
echo "ORVANE_DATA=$ORVANE_DATA"
