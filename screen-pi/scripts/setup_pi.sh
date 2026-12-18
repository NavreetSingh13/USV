#!/usr/bin/env bash
# One-shot bring-up for the Screen Pi (operator console).
#
# Run from the screen-pi folder:
#     sudo bash scripts/setup_pi.sh
#
# What it does:
#   - Installs system packages (NetworkManager, avahi, python deps)
#   - Creates the USV hotspot (SSID USV_NETWORK, Screen IP 192.168.50.10)
#   - Installs + enables usv-hotspot.service so hotspot comes up on every boot
#   - Creates working dirs and validates config
#
# Safe to re-run. It never overwrites an existing
# config/ground_station.yaml.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"
CONFIG="${PROJECT_ROOT}/config/ground_station.yaml"
STATIC_IP=""

# Legacy flag (kept for compatibility): the hotspot script already assigns
# 192.168.50.10/24 to wlan0. Passing --static-ip is not required.
if [[ "${1:-}" == "--static-ip" ]]; then
  STATIC_IP="${2:-}"
  if [[ -z "${STATIC_IP}" ]]; then
    echo "usage: $0 [--static-ip <a.b.c.d>]" >&2
    exit 2
  fi
fi

log()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mXX\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -f "${PROJECT_ROOT}/main.py" ]] || die "run this from screen-pi/scripts/setup_pi.sh"

# ---------------------------------------------------------------- packages #
log "installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends \
  python3 python3-venv python3-tk \
  python3-yaml python3-pil python3-pil.imagetk \
  python3-rpi.gpio \
  iw wireless-tools ethtool \
  avahi-daemon network-manager \
  usb-modeswitch usbutils

log "python: $(python3 --version)"

# ------------------------------------------------------------ ha-low check #
log "checking for a HaLow (802.11ah) interface"
if command -v iw >/dev/null 2>&1; then
  if iw phy 2>/dev/null | grep -qiE '\bAH\b|halow|802\.11ah'; then
    log "HaLow capability found:"
    iw phy 2>/dev/null | grep -iE '\bAH\b|halow|802\.11ah' || true
  else
    warn "no 802.11ah support detected in any phy."
    warn "This Pi will NOT reach ~1 km. Check the radio (see docs/RANGE_TEST.md)."
  fi
else
  warn "iw not available; skipping the HaLow check"
fi
iw dev 2>/dev/null | sed 's/^/    /' || true

# ------------------------------------------------------------------ layout #
log "creating the working directories"
mkdir -p "${PROJECT_ROOT}/missions/inbound" \
         "${PROJECT_ROOT}/output" \
         "${PROJECT_ROOT}/logs"

# The kiosk runs as the desktop user, not root. Directories created here would
# otherwise be root-owned and unwritable, which silently breaks kiosk.log and
# the recorded telemetry CSV.
TARGET_USER="${SUDO_USER:-pi}"
if id "${TARGET_USER}" >/dev/null 2>&1; then
  chown -R "${TARGET_USER}:$(id -gn "${TARGET_USER}")" \
    "${PROJECT_ROOT}/missions" "${PROJECT_ROOT}/output" "${PROJECT_ROOT}/logs" || true
fi

# config/screen.yaml points health checks at an absolute storage path and
# reserves directories for video/event logs. The kiosk must be able to read
# the path and write the subdirectories as its desktop user.
log "creating /var/lib/usv-screen and /var/log/usv-screen"
install -d -o "${TARGET_USER}" -g "$(id -gn "${TARGET_USER}" 2>/dev/null || echo "${TARGET_USER}")" \
  /var/lib/usv-screen /var/lib/usv-screen/video /var/log/usv-screen || true

# ------------------------------------------------------------------ config #
if [[ -f "${CONFIG}" ]]; then
  log "keeping your existing ${CONFIG##*/}"
else
  cat > "${CONFIG}" <<'YAML'
config_version: 1
ground_station:
  # USV hotspot network (Screen Pi creates AP "USV_NETWORK", Boat Pi joins).
  #   Screen Pi (hotspot/gateway): 192.168.50.10
  #   Boat Pi  (static client):    192.168.50.20
  # Pinned for deterministic bring-up (no discovery dependency).
  boat_host: "192.168.50.20"
  bind_ip: "0.0.0.0"
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560
  ping_interval_s: 1.0
  stale_telemetry_s: 2.0
  link_loss_timeout_s: 6.0
  ack_timeout_s: 0.5
  ack_retries: 3
  critical_ack_timeout_s: 0.2
  critical_ack_retries: 8
  critical_commands: "ABORT,HOLD,RETURN_HOME,PAUSE,MANUAL,AUTO"
  video_enabled: true
  video_max_fps: 8.0
  video_stale_s: 3.0
  video_startial_s: 2.0
  video_requested_quality: 50
  video_requested_width: 320
  ui_refresh_ms: 200
  map_trail_points: 5000
  follow_boat: true
  show_cte: true
  log_dir: "./logs"
  output_dir: "./output"
  missions_dir: "./missions/inbound"
  record_telemetry_csv: true
  record_rate_hz: 1.0
  max_event_log: 800
  arm_requires_ack: true
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_send_hz: 10.0
  halow_mode: false
YAML
  log "wrote a default ${CONFIG##*/}"
fi

# --------------------------------------------------------------- hotspot #
log "configuring USV hotspot (SSID=USV_NETWORK, Screen IP=192.168.50.10)"
chmod +x "${PROJECT_ROOT}/scripts/setup_hotspot.sh" \
         "${PROJECT_ROOT}/scripts/start_screen.sh" \
         "${PROJECT_ROOT}/scripts/wifi_setup.py" \
         "${PROJECT_ROOT}/scripts/install_service.sh" \
         "${PROJECT_ROOT}/scripts/install_autostart.sh" || true

# ------------------------------------------------------- internet uplink #
log "detecting and configuring internet uplink interface"
bash "${PROJECT_ROOT}/scripts/setup_internet_uplink.sh" || warn "internet uplink setup had issues (will retry on boot)"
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
systemctl daemon-reload
systemctl enable usv-hotspot.service >/dev/null 2>&1 || true
bash "${PROJECT_ROOT}/scripts/setup_hotspot.sh" || warn "hotspot did not start now (will start on boot)"

# Legacy optional static IP override (non-hotspot setups).
if [[ -n "${STATIC_IP}" ]]; then
  IFACE="$(ip -o route get 192.168.50.20 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)"
  [[ -n "${IFACE}" ]] || IFACE="wlan0"
  log "assigning ${STATIC_IP}/24 to ${IFACE} via systemd-networkd (legacy override)"
  cat > /etc/systemd/network/10-usv-halow.network <<NET
[Match]
Name=${IFACE}

[Network]
Address=${STATIC_IP}/24
NET
  systemctl enable --now systemd-networkd 2>/dev/null || true
  log "verify: ip addr show ${IFACE}"
fi

# ---------------------------------------------------------------- protocol #
if [[ -f "${PROJECT_ROOT}/sync_protocol.py" && -f "${PROJECT_ROOT}/../boat-pi/src/usv/link/protocol.py" ]]; then
  log "re-syncing the shared protocol from the boat source tree"
  python3 "${PROJECT_ROOT}/sync_protocol.py" || warn "sync failed; copy protocol.py manually"
else
  log "boat source tree not present; gslink/protocol.py left as-is"
  log "REMEMBER: it must match the boat's src/usv/link/protocol.py"
fi

# ------------------------------------------------------------------ checks #
log "validating the configuration"
( cd "${PROJECT_ROOT}" && python3 main.py --dry-run ) || die "config check failed"

# ------------------------------------------------------------------ next   #
cat <<NEXT

$(printf '\033[32mSetup complete.\033[0m')

Next steps:
  1. Join the boat's Wi-Fi without a terminal:
       Open "USV Wi-Fi Setup" on the desktop, or run
       sudo bash ${PROJECT_ROOT}/scripts/install_autostart.sh
     which installs that shortcut and the kiosk autostart entry.

  2. Start the kiosk automatically at every login (recommended):
       sudo bash ${PROJECT_ROOT}/scripts/install_autostart.sh

  3. Addressing needs no editing. boat_host: "auto" discovers the boat from
     the first telemetry/pong it sends. This Pi is reachable as
     usv-screen.local; the boat as usv-boat.local. To pin an address
     instead, edit ${CONFIG} and set boat_host to a literal IP or hostname.

  4. Install Python packages if you are running from a virtual environment:
       cd ${PROJECT_ROOT}
       python3 -m venv --system-site-packages venv
       source venv/bin/activate
       pip install --upgrade pip
       pip install -r requirements.txt

  5. Confirm the radio is actually HaLow (only if used):
       iw dev
       iw phy

  6. With the boat powered on and running its boot service, watch for it:
       cd ${PROJECT_ROOT}
       python main.py --headless --duration 30

Read README.md and ../docs/DEPLOYMENT.md for the radio setup, range test and
commissioning checklist.
NEXT
