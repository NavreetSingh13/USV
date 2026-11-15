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
apt-get install -y --no-install-recommends avahi-daemon avahi-utils network-manager
systemctl enable --now avahi-daemon >/dev/null 2>&1 || warn "could not enable avahi"
systemctl enable --now NetworkManager >/dev/null 2>&1 || warn "could not enable NetworkManager"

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
         "${PROJECT_ROOT}/scripts/wifi_setup.py" || true
chown -R "${TARGET_USER}:$(id -gn "${TARGET_USER}")" \
  "${AUTOSTART_DIR}" "${APPLICATIONS_DIR}" \
  "${DESKTOP_DIR}/usv-wifi-setup.desktop" "${DESKTOP_DIR}/usv-kiosk.desktop" || true
# Desktop environments refuse to launch shortcuts that are not executable.
chmod +x "${DESKTOP_DIR}/usv-wifi-setup.desktop" \
         "${DESKTOP_DIR}/usv-kiosk.desktop" || true

# ---------------------------------------------------------------- service #
if systemctl list-unit-files 2>/dev/null | grep -q '^usv-screen\.service'; then
  log "disabling usv-screen.service so the desktop autostart is the only launcher"
  systemctl disable --now usv-screen.service >/dev/null 2>&1 || true
fi

cat <<NEXT

$(printf '\033[32mScreen Pi autostart installed.\033[0m')

  The kiosk starts automatically at the next desktop login. There is also a
  "USV Kiosk" icon on the desktop to start it by hand, without a terminal.
  To start it now, log out and back in, or double-click that icon.

  To join Wi-Fi without a terminal, open "USV Wi-Fi Setup" on the desktop,
  or run:
      python3 ${PROJECT_ROOT}/scripts/wifi_setup.py

  This Pi is reachable as usv-screen.local on the same network.

NEXT
