#!/usr/bin/env bash
# Screen Pi: create/ensure the USV Wi-Fi hotspot (NetworkManager).
# OPTIONAL - only for hotspot mode (NOT needed for same-Wi-Fi test).
#
# Required env vars (no hardcoded secrets/addresses):
#   USV_HOTSPOT_SSID
#   USV_HOTSPOT_PSK
#   USV_SCREEN_IP_CIDR   (e.g. <screen_ip>/24)
# Optional:
#   USV_HOTSPOT_IFACE (default wlan0)
#   USV_HOTSPOT_CON   (default usv-hotspot)

set -euo pipefail

IFNAME="${USV_HOTSPOT_IFACE:-wlan0}"
CON_NAME="${USV_HOTSPOT_CON:-usv-hotspot}"
SSID="${USV_HOTSPOT_SSID:-}"
PSK="${USV_HOTSPOT_PSK:-}"
IP_CIDR="${USV_SCREEN_IP_CIDR:-${USV_SCREEN_IP:-}}"

log() { echo "[usv-hotspot] $*"; }
warn() { echo "[usv-hotspot] WARNING: $*" >&2; }

if [[ -z "$SSID" || -z "$PSK" || -z "$IP_CIDR" ]]; then
  log "Hotspot mode not configured (missing USV_HOTSPOT_SSID/PSK/USV_SCREEN_IP_CIDR). Skipping."
  exit 0
fi

if ! command -v nmcli >/dev/null 2>&1; then
  log "nmcli not found; install NetworkManager first"
  exit 1
fi

nmcli radio wifi on >/dev/null 2>&1 || true

COMMON_ARGS=(
  connection.interface-name "$IFNAME"
  802-11-wireless.mode ap
  802-11-wireless.ssid "$SSID"
  802-11-wireless.band bg
  802-11-wireless.channel 6
  wifi-sec.key-mgmt wpa-psk
  wifi-sec.psk "$PSK"
  ipv4.method manual
  ipv4.addresses "$IP_CIDR"
  ipv4.never-default yes
  ipv6.method ignore
  connection.autoconnect yes
  connection.autoconnect-priority 100
)

if nmcli -t -f NAME connection show | grep -Fxq "$CON_NAME"; then
  log "updating existing connection $CON_NAME"
  nmcli connection modify "$CON_NAME" "${COMMON_ARGS[@]}"
else
  log "creating hotspot connection $CON_NAME on $IFNAME"
  nmcli connection add type wifi ifname "$IFNAME" con-name "$CON_NAME" \
    ssid "$SSID" "${COMMON_ARGS[@]}"
fi

ACTIVE_WIFI="$(nmcli -t -f NAME,TYPE,DEVICE connection show --active 2>/dev/null | grep ":802-11-wireless:${IFNAME}$" | cut -d: -f1 | grep -vFx "$CON_NAME" | head -n 1 || true)"
if [ -n "$ACTIVE_WIFI" ]; then
  warn "$IFNAME is in use by Wi-Fi client '$ACTIVE_WIFI'. Not starting hotspot to avoid breaking internet."
  exit 0
fi

if ! nmcli --wait 30 connection up "$CON_NAME" ifname "$IFNAME"; then
  log "first activation failed, retrying in 5s..."
  sleep 5
  nmcli --wait 30 connection up "$CON_NAME" ifname "$IFNAME"
fi

log "hotspot active: SSID=$SSID IP=$IP_CIDR"
