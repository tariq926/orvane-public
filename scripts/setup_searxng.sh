#!/usr/bin/env bash
# Run SearXNG for Orvane's web search (Phase 4.4): rootless podman, on 127.0.0.1:8888 only.
#
# SearXNG forwards each query to public search engines without your cookies or identity.
# It runs as a Podman Quadlet user service, from a pinned image, and starts with your session.
# Re-running is safe: the secret key is kept and the service is restarted.
#
# Undo:  systemctl --user disable --now orvane-searxng
#        rm ~/.config/containers/systemd/orvane-searxng.container
#        rm -r ~/.config/orvane/searxng && systemctl --user daemon-reload
set -euo pipefail

IMAGE="docker.io/searxng/searxng:2026.10.4-d48c4b555"
PORT=8888
SETTINGS_DIR="$HOME/.config/orvane/searxng"
UNIT_DIR="$HOME/.config/containers/systemd"
UNIT="$UNIT_DIR/orvane-searxng.container"

command -v podman >/dev/null || { echo "podman is not installed." >&2; exit 1; }
mkdir -p "$SETTINGS_DIR" "$UNIT_DIR"

if [[ -f "$SETTINGS_DIR/settings.yml" ]]; then
  SECRET=$(grep -oP '(?<=secret_key: ")[0-9a-f]+' "$SETTINGS_DIR/settings.yml")
else
  SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
fi

# The container's own user must read this; the key only signs SearXNG's own cookies.
cat >"$SETTINGS_DIR/settings.yml" <<YAML
# Written by Orvane's scripts/setup_searxng.sh. Local, single user, loopback only.
use_default_settings: true
general:
  instance_name: "Orvane search"
server:
  secret_key: "$SECRET"
  limiter: false
  image_proxy: false
  base_url: "http://127.0.0.1:$PORT/"
search:
  safe_search: 1
  formats:
    - html
    - json
outgoing:
  request_timeout: 4.0
YAML
chmod 0644 "$SETTINGS_DIR/settings.yml"

cat >"$UNIT" <<UNIT
# Written by Orvane's scripts/setup_searxng.sh.
[Unit]
Description=SearXNG for Orvane (loopback only)
After=network-online.target

[Container]
Image=$IMAGE
PublishPort=127.0.0.1:$PORT:8080
Volume=$SETTINGS_DIR:/etc/searxng:Z
NoNewPrivileges=true

[Service]
Restart=on-failure

[Install]
WantedBy=default.target
UNIT

podman image exists "$IMAGE" || podman pull "$IMAGE"
systemctl --user daemon-reload
systemctl --user restart orvane-searxng
for _ in $(seq 60); do
  curl -fs -o /dev/null "http://127.0.0.1:$PORT/healthz" && break
  sleep 1
done
curl -fs -o /dev/null "http://127.0.0.1:$PORT/healthz" \
  && echo "SearXNG is running on http://127.0.0.1:$PORT" \
  || { echo "SearXNG did not start; see: journalctl --user -u orvane-searxng" >&2; exit 1; }
