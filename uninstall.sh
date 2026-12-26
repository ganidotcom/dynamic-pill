#!/usr/bin/env bash
set -euo pipefail

echo "==> Stopping and disabling Dynamic Pill service..."
systemctl --user disable --now dynamic-pill.service 2>/dev/null || true
"$HOME/.local/bin/dynamic-pill" --quit 2>/dev/null || true

rm -f "$HOME/.config/systemd/user/dynamic-pill.service"
rm -f "$HOME/.local/share/applications/dynamic-pill.desktop"
rm -f "$HOME/.local/share/icons/hicolor/scalable/apps/dynamic-pill.svg"
rm -f "$HOME/.local/bin/dynamic-pill"

systemctl --user daemon-reload 2>/dev/null || true
echo "==> Dynamic Pill cleanly uninstalled."
