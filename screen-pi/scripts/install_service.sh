#!/usr/bin/env bash
# Install the Screen Pi stack as a boot service (alternative to desktop autostart).
#
# Run once on the Screen Pi:
#     sudo bash scripts/install_service.sh
#
# Installs:
#   - usv-hotspot.service  (creates USV_NETWORK, static 192.168.50.10)
#   - usv-screen.service   (runs kiosk; requires a display session - prefer install_autostart.sh)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"

log()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mXX\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -f "${PROJECT_ROOT}/main.py" ]] || die "run this from screen_pi/scripts/install_service.sh"

TARGET_USER="${SUDO_USER:-pi}"
if ! id "${TARGET_USER}" >/dev/null 2>&1; then
  TARGET_USER="$(id -un)"
fi

log "setting hostname to usv-screen (reachable as usv-screen.local)"
hostnamectl set-hostname usv-screen
if ! grep -q 'usv-screen' /etc/hosts; then
  printf '127.0.1.1\tusv-screen\n' >> /etc/hosts
fi

log "installing avahi and NetworkManager"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends avahi-daemon avahi-utils network-manager
systemctl enable --now avahi-daemon >/dev/null 2>&1 || warn "could not enable avahi"
systemctl enable --now NetworkManager >/dev/null 2>&1 || warn "could not enable NetworkManager"

chmod +x "${PROJECT_ROOT}/scripts/start_screen.sh" \
         "${PROJECT_ROOT}/scripts/setup_hotspot.sh" \
         "${PROJECT_ROOT}/scripts/wifi_setup.py" || true

log "installing usv-hotspot.service"
cat > /etc/systemd/system/usv-hotspot.service <<EOF
[Unit]
Description=USV Screen hotspot (USV_NETWORK)
Wants=NetworkManager.service
After=NetworkManager.service

[Service]
Type=oneshot
ExecStart=${PROJECT_ROOT}/scripts/setup_hotspot.sh
RemainAfterExit=yes
TimeoutStartSec=60

[Install]
WantedBy=multi-user.target
EOF

log "installing usv-screen.service"
cat > /etc/systemd/system/usv-screen.service <<EOF
[Unit]
Description=USV Screen Kiosk
After=network-online.target usv-hotspot.service
Wants=network-online.target usv-hotspot.service

[Service]
Type=simple
User=${TARGET_USER}
WorkingDirectory=${PROJECT_ROOT}
ExecStart=${PROJECT_ROOT}/scripts/start_screen.sh
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
SyslogIdentifier=usv-screen
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now usv-hotspot.service
systemctl start usv-hotspot.service || warn "hotspot did not start now (will retry on boot)"
systemctl enable usv-screen.service

cat <<NEXT

$(printf '\033[32mScreen Pi hotspot service installed.\033[0m')

  Hotspot:  SSID=USV_NETWORK  Screen IP=192.168.50.10
  Boat IP:  192.168.50.20 (set on boat by boat_pi/scripts/setup_network.sh)
  Status:   systemctl status usv-hotspot --no-pager
  Logs:     journalctl -u usv-screen -f

  NOTE: for a touchscreen desktop session prefer:
      sudo bash ${PROJECT_ROOT}/scripts/install_autostart.sh
  (install_autostart.sh also installs/enables the hotspot.)

NEXT
