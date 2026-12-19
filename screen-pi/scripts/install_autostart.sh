#!/usr/bin/env bash
# Install the Screen Pi kiosk so it starts without a terminal.
#
# Run once on the Screen Pi:
#     sudo bash scripts/install_autostart.sh
#
# What it does:
#   1. Sets the hostname to usv-screen and enables avahi, so the Pi is
#      reachable as usv-screen.local with no IP address to remember.
#   2. Installs an XDG autostart entry that launches the kiosk when the
#      desktop session comes up. This is more reliable than a system service
#      on a Pi with an auto-login desktop, because DISPLAY belongs to the
#      session, not to systemd.
#   3. Adds "USV Kiosk" and "USV Wi-Fi Setup" desktop shortcuts, so the
#      console can be started and a network joined without a terminal.
#   4. Disables the optional usv-screen.service if it exists, so the kiosk is
#      not launched twice.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"

log()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mXX\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -f "${PROJECT_ROOT}/main.py" ]] || die "run this from screen_pi/scripts/install_autostart.sh"

TARGET_USER="${SUDO_USER:-pi}"
if ! id "${TARGET_USER}" >/dev/null 2>&1; then
  TARGET_USER="$(id -un)"
fi
TARGET_HOME="$(getent passwd "${TARGET_USER}" | cut -d: -f6)"
[[ -n "${TARGET_HOME}" && -d "${TARGET_HOME}" ]] || die "cannot find home for ${TARGET_USER}"

# --------------------------------------------------------------- identity #
log "setting hostname to usv-screen (reachable as usv-screen.local)"
hostnamectl set-hostname usv-screen
if ! grep -q 'usv-screen' /etc/hosts; then
  printf '127.0.1.1\tusv-screen\n' >> /etc/hosts
fi

log "installing avahi and NetworkManager"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends avahi-daemon avahi-utils network-manager usb-modeswitch usbutils
systemctl enable --now avahi-daemon >/dev/null 2>&1 || warn "could not enable avahi"
systemctl enable --now NetworkManager >/dev/null 2>&1 || warn "could not enable NetworkManager"

# --------------------------------------------------------------- internet uplink #
log "installing usv-internet.service (auto-detect eth0/USB Wi-Fi for internet)"
chmod +x "${PROJECT_ROOT}/scripts/setup_internet_uplink.sh" || true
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
systemctl daemon-reload
systemctl enable --now usv-internet.service
systemctl start usv-internet.service || warn "internet uplink not configured yet (will retry on boot)"

# --------------------------------------------------------------- hotspot #
log "installing usv-hotspot.service (optional hotspot mode; skip for same-Wi-Fi test)"
chmod +x "${PROJECT_ROOT}/scripts/setup_hotspot.sh" \
         "${PROJECT_ROOT}/scripts/start_screen.sh" \
         "${PROJECT_ROOT}/scripts/wifi_setup.py" \
         "${PROJECT_ROOT}/scripts/install_service.sh" || true
cat > /etc/systemd/system/usv-hotspot.service <<EOF
[Unit]
Description=USV Screen hotspot (optional)
Wants=NetworkManager.service
After=NetworkManager.service usv-internet.service

[Service]
Type=oneshot
ExecStart=${PROJECT_ROOT}/scripts/setup_hotspot.sh
RemainAfterExit=yes
TimeoutStartSec=60

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable usv-hotspot.service >/dev/null 2>&1 || true
# Start now (best-effort; also runs on every boot).
systemctl start usv-hotspot.service || warn "hotspot did not start now (will start on boot)"

# --------------------------------------------------------------- auto-login #
# The kiosk is an XDG autostart entry, so it only starts once a desktop session
# exists. Without auto-login the Pi stops at the login prompt and the operator
# has to attach a keyboard just to reach the console. Desktop auto-login is the
# missing half of "start it without a terminal".
if command -v raspi-config >/dev/null 2>&1; then
  log "enabling desktop auto-login (raspi-config B4)"
  raspi-config nonint do_boot_behaviour B4 \
    || warn "could not enable desktop auto-login; set it in raspi-config"
else
  warn "raspi-config not found; enable desktop auto-login manually"
fi

# --------------------------------------------------------------- runtime dir #
# config/screen.yaml uses absolute paths for the health check and reserves
# video/event-log directories. Create them as the desktop user so the kiosk can
# write there without root.
log "creating /var/lib/usv-screen and /var/log/usv-screen"
install -d -o "${TARGET_USER}" -g "$(id -gn "${TARGET_USER}")" \
  /var/lib/usv-screen /var/lib/usv-screen/video /var/log/usv-screen || true

# --------------------------------------------------------------- autostart #
AUTOSTART_DIR="${TARGET_HOME}/.config/autostart"
APPLICATIONS_DIR="${TARGET_HOME}/.local/share/applications"
DESKTOP_DIR="${TARGET_HOME}/Desktop"
install -d -o "${TARGET_USER}" -g "$(id -gn "${TARGET_USER}")" \
  "${AUTOSTART_DIR}" "${APPLICATIONS_DIR}" "${DESKTOP_DIR}"

log "installing the kiosk autostart entry"
cat > "${AUTOSTART_DIR}/usv-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=USV Kiosk
Comment=USV operator console
Exec=${PROJECT_ROOT}/scripts/start_screen.sh
Path=${PROJECT_ROOT}
Terminal=false
X-GNOME-Autostart-enabled=true
EOF

log "installing the Wi-Fi setup shortcut"
cat > "${APPLICATIONS_DIR}/usv-wifi-setup.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=USV Wi-Fi Setup
Comment=Join a Wi-Fi network without a terminal
Exec=python3 ${PROJECT_ROOT}/scripts/wifi_setup.py
Path=${PROJECT_ROOT}
Terminal=false
Categories=Network;Settings;
EOF
cp "${APPLICATIONS_DIR}/usv-wifi-setup.desktop" "${DESKTOP_DIR}/usv-wifi-setup.desktop"

# A clickable kiosk icon as well: if the autostart entry is ever disabled, the
# operator can still launch the console without opening a terminal.
log "installing the kiosk desktop shortcut"
cat > "${APPLICATIONS_DIR}/usv-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=USV Kiosk
Comment=USV operator console
Exec=${PROJECT_ROOT}/scripts/start_screen.sh
Path=${PROJECT_ROOT}
Terminal=false
Categories=Science;Utility;
EOF
cp "${APPLICATIONS_DIR}/usv-kiosk.desktop" "${DESKTOP_DIR}/usv-kiosk.desktop"

chmod +x "${PROJECT_ROOT}/scripts/start_screen.sh" \
         "${PROJECT_ROOT}/scripts/wifi_setup.py" \
         "${PROJECT_ROOT}/scripts/setup_hotspot.sh" \
         "${PROJECT_ROOT}/scripts/install_service.sh" || true
chown -R "${TARGET_USER}:$(id -gn "${TARGET_USER}")" \
  "${AUTOSTART_DIR}" "${APPLICATIONS_DIR}" \
  "${DESKTOP_DIR}/usv-wifi-setup.desktop" "${DESKTOP_DIR}/usv-kiosk.desktop" || true
# Desktop environments refuse to launch shortcuts that are not executable.
chmod +x "${DESKTOP_DIR}/usv-wifi-setup.desktop" \
         "${DESKTOP_DIR}/usv-kiosk.desktop" || true
# GNOME/Thunar additionally require the "trusted" flag before a double-click
# launches the program instead of opening the file in an editor. Best-effort:
# gio needs the user's session bus, which is not present during an SSH install.
for icon in "${DESKTOP_DIR}/usv-kiosk.desktop" "${DESKTOP_DIR}/usv-wifi-setup.desktop"; do
  sudo -u "${TARGET_USER}" gio set "${icon}" metadata::trusted true 2>/dev/null \
    || warn "could not mark ${icon##*/} trusted; right-click â†’ Allow Launching"
done

# ---------------------------------------------------------------- service #
if systemctl list-unit-files 2>/dev/null | grep -q '^usv-screen\.service'; then
  log "disabling usv-screen.service so the desktop autostart is the only launcher"
  systemctl disable --now usv-screen.service >/dev/null 2>&1 || true
fi

cat <<NEXT

$(printf '\033[32mScreen Pi autostart installed.\033[0m')

  The kiosk starts automatically after the next reboot. Desktop auto-login
  was enabled, so no keyboard or terminal is needed to reach the console.
  There is also a "USV Kiosk" icon on the desktop to start it by hand.

  To join Wi-Fi without a terminal, open "USV Wi-Fi Setup" on the desktop,
  or run:
      python3 ${PROJECT_ROOT}/scripts/wifi_setup.py

  This Pi is reachable as usv-screen.local on the same network.

  Reboot now to apply auto-login and the hostname:
      sudo reboot

NEXT

