#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_FILE="$SYSTEMD_USER_DIR/kurocat-brain.service"

echo "[1/3] Checking configuration..."
if [[ ! -f "$REPO_DIR/config.json" ]]; then
  cp "$REPO_DIR/config.example.json" "$REPO_DIR/config.json"
  echo "Created $REPO_DIR/config.json from config.example.json."
  echo "Please edit config.json to fill in your API key and preferred model."
else
  echo "Found existing $REPO_DIR/config.json, keeping it."
fi

echo "[2/3] Installing systemd user service..."
mkdir -p "$SYSTEMD_USER_DIR"
sed "s|__WORKDIR__|$REPO_DIR|g" "$REPO_DIR/systemd/kurocat-brain.service.template" > "$SERVICE_FILE"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now kurocat-brain.service
  echo "[3/3] Service enabled and started: kurocat-brain.service"
  echo "Check logs with: journalctl --user -u kurocat-brain.service -f"
else
  echo "[3/3] systemctl not found; you can run manually:"
  echo "  python3 \"$REPO_DIR/brain.py\" --daemon"
fi
