#!/usr/bin/env bash
# Install the Boat Pi stack as a boot service.
#
# Run once on the Boat Pi:
#     sudo bash scripts/install_service.sh
#
# What it does:
#   1. Sets the hostname to usv-boat and enables avahi, so the screen Pi can
#      reach it as usv-boat.local without a static IP.
#   2. Installs /etc/systemd/system/usv-boat.service pointing at this checkout
#      and runs it in remote + headless mode. The boat Pi has no display in
#      normal operation, and the kiosk lives on the other Pi.
#   3. Enables and starts the service now, and again on every boot.
#
# Re-run it after moving the checkout: the unit embeds the absolute path.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"

log()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mXX\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -f "${PROJECT_ROOT}/main.py" ]] || die "run this from boat-pi/scripts/install_service.sh"

TARGET_USER="${SUDO_USER:-pi}"
if ! id "${TARGET_USER}" >/dev/null 2>&1; then
  TARGET_USER="$(id -un)"
fi

log "setting hostname to usv-boat (reachable as usv-boat.local)"
hostnamectl set-hostname usv-boat
if ! grep -q 'usv-boat' /etc/hosts; then
  printf '127.0.1.1\tusv-boat\n' >> /etc/hosts
fi

log "installing avahi and NetworkManager"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends avahi-daemon avahi-utils network-manager
systemctl enable --now avahi-daemon >/dev/null 2>&1 || warn "could not enable avahi"
systemctl enable --now NetworkManager >/dev/null 2>&1 || warn "could not enable NetworkManager"

chmod +x "${PROJECT_ROOT}/scripts/start_boat.sh" \
         "${PROJECT_ROOT}/scripts/setup_network.sh" \
         "${PROJECT_ROOT}/scripts/install_service.sh" || true

# ---------------------------------------------------------------- network #
log "installing usv-network.service (optional network profile; skip for same-Wi-Fi DHCP test)"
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

log "installing usv-boat.service"
cat > /etc/systemd/system/usv-boat.service <<EOF
[Unit]
Description=USV Boat Computer (remote/headless)
After=network-online.target usv-network.service
Wants=network-online.target usv-network.service

[Service]
Type=simple
User=${TARGET_USER}
WorkingDirectory=${PROJECT_ROOT}
ExecStart=${PROJECT_ROOT}/scripts/start_boat.sh --remote --headless
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
SyslogIdentifier=usv-boat

# Resource limits: leave headroom for the camera pipeline.
MemoryLimit=768M
CPUQuota=90%

Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable usv-network.service >/dev/null 2>&1 || true
systemctl start usv-network.service || warn "boat network not connected yet (screen hotspot may be off)"
systemctl enable --now usv-boat.service

cat <<NEXT

$(printf '\033[32mBoat Pi service installed and started.\033[0m')

  Status:   systemctl status usv-boat --no-pager
  Logs:     journalctl -u usv-boat -f
  Restart:  sudo systemctl restart usv-boat

  This Pi is reachable as usv-boat.local on the same network.
  It starts automatically on every boot; no terminal is needed.

NEXT

