#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUI_DOMAIN="gui/$(id -u)"

if [[ -d "$HOME/Library/LaunchAgents" ]]; then
  for plist in "$HOME/Library/LaunchAgents"/*.plist; do
    [[ -e "$plist" ]] || continue
    if grep -qE "daily_autopilot\.py|${SCRIPT_DIR}|gta6autopilot" "$plist" 2>/dev/null; then
      label="$(basename "$plist" .plist)"
      launchctl bootout "${GUI_DOMAIN}/${label}" 2>/dev/null || launchctl unload "$plist" 2>/dev/null || true
      rm -f "$plist"
      echo "[SUCCESS] Unloaded and removed LaunchAgent: $plist"
    fi
  done
fi

echo "[INFO] Zero active clipper LaunchAgents remain."
