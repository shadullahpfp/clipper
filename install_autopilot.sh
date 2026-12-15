#!/usr/bin/env bash
set -euo pipefail

# Terminal-only installer for Viral Clips CLI (default: `gta6` & `gta6up`).
# Permanently removes any background LaunchAgent timers belonging to this repo
# and registers dynamic shell aliases so execution runs ONLY from Terminal.

ALIAS_NAME="${CLIPPER_ALIAS:-gta6}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --alias)
      ALIAS_NAME="${2:-gta6}"
      shift 2
      ;;
    *)
      shift
      ;;
  esac
done

UPLOAD_ALIAS_NAME="${ALIAS_NAME}up"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PY="${SCRIPT_DIR}/.venv/bin/python"
GUI_DOMAIN="gui/$(id -u)"

# 1. Disable & remove any legacy background LaunchAgents belonging to this repo
if [[ -d "$HOME/Library/LaunchAgents" ]]; then
  for plist in "$HOME/Library/LaunchAgents"/*.plist; do
    [[ -e "$plist" ]] || continue
    if grep -qE "daily_autopilot\.py|${SCRIPT_DIR}|gta6autopilot" "$plist" 2>/dev/null; then
      label="$(basename "$plist" .plist)"
      launchctl bootout "${GUI_DOMAIN}/${label}" 2>/dev/null || launchctl unload "$plist" 2>/dev/null || true
      rm -f "$plist"
      echo "[CLEANUP] Removed background LaunchAgent: $plist"
    fi
  done
fi

if [[ ! -x "$VENV_PY" ]]; then
  echo "[WARNING] .venv python not found yet at $VENV_PY (create .venv before running ${ALIAS_NAME})."
fi

# 2. Register Terminal-only aliases cleanly in ~/.zshrc (and ~/.bashrc if present)
register_aliases_in_rc() {
  local rc_file="$1"
  local tmp_rc
  tmp_rc="$(mktemp)"
  touch "$rc_file"

  awk -v a1="$ALIAS_NAME" -v a2="$UPLOAD_ALIAS_NAME" '
    /^# >>> gta6-clipper aliases >>>$/ { skip=1; next }
    /^# <<< gta6-clipper aliases <<<$/ { skip=0; next }
    $0 ~ ("^alias " a1 "=") || $0 ~ ("^alias " a2 "=") { next }
    !skip { print }
  ' "$rc_file" > "$tmp_rc"

  cat >> "$tmp_rc" << EOF

# >>> gta6-clipper aliases >>>
alias ${ALIAS_NAME}="cd \"${SCRIPT_DIR}\" && ./.venv/bin/python check_daily.py"
alias ${UPLOAD_ALIAS_NAME}="cd \"${SCRIPT_DIR}\" && ./.venv/bin/python check_upload.py"
# <<< gta6-clipper aliases <<<
EOF
  mv "$tmp_rc" "$rc_file"
  echo "[OK] Registered '${ALIAS_NAME}' and '${UPLOAD_ALIAS_NAME}' aliases in ${rc_file}"
}

register_aliases_in_rc "$HOME/.zshrc"
if [[ -f "$HOME/.bashrc" ]] || [[ "${SHELL:-}" == *"bash"* ]]; then
  register_aliases_in_rc "$HOME/.bashrc"
fi

echo ""
echo "[INFO] Background daemons are disabled (Terminal-only mode enforced)."
echo "[INFO] Reload your shell ('source ~/.zshrc') and run: ${ALIAS_NAME}"
