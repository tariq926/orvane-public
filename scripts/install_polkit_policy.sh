#!/usr/bin/env bash
# Install Orvane's polkit policy, so tier 3 and irreversible approvals ask for your system
# password in the desktop's own dialog instead of a code on the terminal (ADR 0025).
# Needs sudo once. Restart orvane-daemon afterwards; it logs `approval.second_factor factor=system`.
# Remove with: sudo rm /usr/share/polkit-1/actions/org.orvane.approve.policy
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
POLICY="$ROOT/packaging/polkit/org.orvane.approve.policy"
TARGET=/usr/share/polkit-1/actions/org.orvane.approve.policy

command -v pkcheck >/dev/null || { echo "polkit (pkcheck) is not installed." >&2; exit 1; }
sudo install -o root -g root -m 0644 "$POLICY" "$TARGET"
pkaction --action-id org.orvane.approve --verbose
echo "Installed. Restart orvane-daemon to use your system password for approvals."
