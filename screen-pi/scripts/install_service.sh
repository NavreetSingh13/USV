#!/usr/bin/env bash
# Install the Screen Pi stack as a boot service (alternative to desktop autostart).
#
# Run once on the Screen Pi:
#     sudo bash scripts/install_service.sh
#
# Installs:
#   - usv-hotspot.service      (optional hotspot mode; not needed for same-Wi-Fi test)
#   - usv-internet.service     (auto-configures internet uplink on eth0/USB Wi-Fi)
#   - usv-screen.service       (runs kiosk; requires a display session - prefer install_autostart.sh)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"

log()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mXX\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -f "${PROJECT_ROOT}/main.py" ]] || die "run this from screen-pi/scripts/install_service.sh"

TARGET_USER="${SUDO_USER:-pi}"
if ! id "${TARGET_USER}" >/dev/null 2>&1; then
  TARGET_USER="$(id -un)"
fi

log "setting hostname to usv-screen (reachable as usv-screen.local)"
hostnamectl set-hostname usv-screen
if ! grep -q 'usv-screen' /etc/hosts; then
  printf '127.0.1.1\tusv-screen\n' >> /etc/hosts
fi

log "installing avahi, NetworkManager, and USB tools"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends avahi-daemon avahi-utils network-manager usb-modeswitch usbutils
systemctl enable --now avahi-daemon >/dev/null 2>&1 || warn "could not enable avahi"
systemctl enable --now NetworkManager >/dev/null 2>&1 || warn "could not enable NetworkManager"

chmod +x "${PROJECT_ROOT}/scripts/start_screen.sh" \
         "${PROJECT_ROOT}/scripts/setup_hotspot.sh" \
         "${PROJECT_ROOT}/scripts/setup_internet_uplink.sh" \
         "${PROJECT_ROOT}/scripts/wifi_setup.py" || true

log "installing usv-hotspot.service"
cat > /etc/systemd/system/usv-hotspot.service <<EOF
[Unit]
Description=USV Screen hotspot (optional)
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

log "installing usv-internet.service"
cat > /etc/systemd/system/usv-internet.service <<EOF
[Unit]
Description=USV Screen internet uplink (auto-detect eth0/USB Wi-Fi)
Wants=NetworkManager.service
After=NetworkManager.service
Before=usv-hotspot.service

[Service]
Type=oneshot
ExecStart=${PROJECT_ROOT}/scripts/setup_internet_uplink.sh
RemainAfterExit=yes
TimeoutStartSec=60
# Don't fail boot if no internet yet; script handles it
SuccessExitStatus=0 1

[Install]
WantedBy=multi-user.target
EOF

log "installing usv-screen.service"
cat > /etc/systemd/system/usv-screen.service <<EOF
[Unit]
Description=USV Screen Kiosk
After=network-online.target usv-hotspot.service usv-internet.service
Wants=network-online.target usv-hotspot.service usv-internet.service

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
systemctl enable --now usv-internet.service
systemctl start usv-internet.service || warn "internet uplink not configured yet (will retry on boot)"
systemctl enable --now usv-hotspot.service
systemctl start usv-hotspot.service || warn "hotspot did not start now (will retry on boot)"
systemctl enable usv-screen.service

cat <<NEXT

$(printf '\033[32mScreen Pi services installed.\033[0m')

  Hotspot:  optional (disabled for same-Wi-Fi test; configure env vars if needed)
  Boat:     discovered automatically (boat_host=auto) on same Wi-Fi
  Internet: Auto-detected on eth0 or USB Wi-Fi (usv-internet.service)
  Status:   systemctl status usv-hotspot usv-internet --no-pager
  Logs:     journalctl -u usv-screen -f

  NOTE: for a touchscreen desktop session prefer:
      sudo bash ${PROJECT_ROOT}/scripts/install_autostart.sh
  (install_autostart.sh also installs/enables the hotspot and internet.)

NEXT


