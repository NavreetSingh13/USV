#!/usr/bin/env bash
# Boat Pi bring-up for the USV stack (same-Wi-Fi or optional hotspot mode).
#
# Run on the boat Pi (Raspberry Pi OS Bookworm or later):
#     sudo bash scripts/setup_pi.sh
#
# Does:
#   1. Enables UART (GNSS) and I2C (battery monitor).
#   2. Installs runtime packages (incl. NetworkManager).
#   3. Grants gpio/i2c/spi/video/dialout groups.
#   4. Installs + enables usv-network.service so the boat auto-connects to
#      the configured Wi-Fi (set USV_HOTSPOT_SSID/PSK/USV_BOAT_IP env vars).
#
# After it finishes: reboot.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"

log()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$*" >&2; }

echo "==> Enabling the hardware serial port (no login console) and I2C"
raspi-config nonint do_serial 2 || true   # 2 = UART enabled, login console off
raspi-config nonint do_i2c 0 || true      # 0 = I2C enabled

echo "==> Installing system + Python runtime packages"
apt-get update
apt-get install -y \
  python3 \
  python3-pip \
  python3-yaml \
  python3-pyproj \
  python3-shapely \
  python3-serial \
  python3-lgpio \
  python3-picamera2 \
  python3-pil \
  python3-pil.imagetk \
  python3-tk \
  python3-smbus2 \
  i2c-tools \
  network-manager \
  avahi-daemon avahi-utils \
  || echo "==> some packages unavailable; continuing"

echo "==> Granting gpio, i2c, spi, camera (video) and serial (dialout) access to ${SUDO_USER:-$USER}"
TARGET_USER="${SUDO_USER:-$USER}"
usermod -a -G gpio,i2c,spi,video,dialout "$TARGET_USER" || true

# ---------------------------------------------------------------- network #
log "configuring network profile (same-Wi-Fi use DHCP/manual as needed; hotspot mode uses env vars)"
chmod +x "${PROJECT_ROOT}/scripts/setup_network.sh" \
         "${PROJECT_ROOT}/scripts/start_boat.sh" \
         "${PROJECT_ROOT}/scripts/install_service.sh" || true

cat > /etc/systemd/system/usv-network.service <<EOF
[Unit]
Description=USV Boat network (optional profile)
Wants=NetworkManager.service
After=NetworkManager.service
Before=usv-boat.service

[Service]
Type=oneshot
ExecStart=${PROJECT_ROOT}/scripts/setup_network.sh
RemainAfterExit=yes
# Do not fail boot if screen hotspot not up yet; NM autoconnect handles it.
SuccessExitStatus=0 1 2 3 4 5 6 7 8 9 10
TimeoutStartSec=60

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable NetworkManager avahi-daemon >/dev/null 2>&1 || true
systemctl enable usv-network.service >/dev/null 2>&1 || true
# Apply profile now (connect will happen when hotspot is visible).
bash "${PROJECT_ROOT}/scripts/setup_network.sh" || warn "network not connected yet (screen hotspot may be off) - will autoconnect on boot"

echo
echo "Done. Reboot now so UART/I2C/group changes take effect:"
echo "    sudo reboot"
echo
echo "Post-boot verifications:"
echo "    ls -l /dev/ttyAMA0"
echo "    i2cdetect -y 1"
echo "    nmcli -t -f NAME,DEVICE connection show --active   # should show usv-network on wlan0"
echo "    ip -4 addr show wlan0                              # verify boat IP on same Wi-Fi"
echo "    ping -c 2 <SCREEN_PI_IP>                           # screen pi on same Wi-Fi"

