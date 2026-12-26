#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
SYSTEMD_DIR="$HOME/.config/systemd/user"

chmod +x "$APP_DIR/dynamic-pill"

mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICON_DIR" "$SYSTEMD_DIR"
ln -sf "$APP_DIR/dynamic-pill" "$BIN_DIR/dynamic-pill"

cat > "$ICON_DIR/dynamic-pill.svg" <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#1b3a6b"/>
      <stop offset="55%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#1e293b"/>
    </linearGradient>
    <linearGradient id="rim" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#ffffff" stop-opacity="0.75"/>
      <stop offset="100%" stop-color="#60a5fa" stop-opacity="0.35"/>
    </linearGradient>
  </defs>
  <rect x="10" y="36" width="108" height="56" rx="28" fill="url(#bg)" stroke="url(#rim)" stroke-width="3"/>
  <circle cx="38" cy="64" r="9" fill="#34d399"/>
  <rect x="56" y="59" width="28" height="10" rx="5" fill="#f8fafc" opacity="0.92"/>
  <circle cx="96" cy="64" r="6" fill="#60a5fa"/>
</svg>
EOF

cat > "$APPS_DIR/dynamic-pill.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Dynamic Pill
Comment=Optical Glass Desktop Island HUD (Media, OSD, Quick Controls & Focus Shelf)
Exec=$BIN_DIR/dynamic-pill
Icon=dynamic-pill
Terminal=false
Categories=Utility;AudioVideo;
StartupNotify=false
X-GNOME-Autostart-enabled=true
EOF

cat > "$SYSTEMD_DIR/dynamic-pill.service" <<EOF
[Unit]
Description=Dynamic Pill Optical Glass Desktop HUD
After=graphical-session.target pipewire.service
PartOf=graphical-session.target

[Service]
Type=simple
Environment=GDK_BACKEND=x11
ExecStart=$BIN_DIR/dynamic-pill
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
EOF

systemctl --user import-environment DISPLAY XAUTHORITY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS XDG_CURRENT_DESKTOP 2>/dev/null || true
systemctl --user daemon-reload
systemctl --user enable --now dynamic-pill.service

echo "==> Dynamic Pill installed and started!"
echo "    CLI:     ~/.local/bin/dynamic-pill [--toggle | --tab media|controls|focus | --osd-demo | --reset-pos | --quit]"
echo "    Service: systemctl --user status dynamic-pill.service"
