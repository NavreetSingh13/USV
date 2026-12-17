#!/usr/bin/env bash
# Screen Pi: create/ensure the USV Wi-Fi hotspot (NetworkManager).
#
# Real deployed values:
#   SSID:     USV_NETWORK
#   WPA2 PSK: USVNetwork2026
#   Screen:   192.168.50.10/24 (hotspot gateway)
#   Boat:     192.168.50.20/24 (static, assigned on the boat)
#
# This script is idempotent and is run by usv-hotspot.service at every boot.
# Configure the Screen Pi internet uplink separately (eth0 or a second Wi-Fi
# device); this hotspot uses wlan0 and is set never-default so it does not
# steal the default route.

set -euo pipefail

IFNAME="${USV_HOTSPOT_IFACE:-wlan0}"
CON_NAME="${USV_HOTSPOT_CON:-usv-hotspot}"
SSID="${USV_HOTSPOT_SSID:-USV_NETWORK}"
PSK="${USV_HOTSPOT_PSK:-USVNetwork2026}"
IP_CIDR="${USV_SCREEN_IP:-192.168.50.10/24}"

log() { echo "[usv-hotspot] $*"; }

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
  log "creating hotspot connection $CON_NAME ($SSID on $IFNAME)"
  nmcli connection add type wifi ifname "$IFNAME" con-name "$CON_NAME" \
    ssid "$SSID" "${COMMON_ARGS[@]}"
fi

# --wait lets NetworkManager settle during boot; retry once for slow radios.
if ! nmcli --wait 30 connection up "$CON_NAME" ifname "$IFNAME"; then
  log "first activation failed, retrying in 5s..."
  sleep 5
  nmcli --wait 30 connection up "$CON_NAME" ifname "$IFNAME"
fi

log "hotspot active: SSID=$SSID IP=$IP_CIDR"
nmcli -g GENERAL.STATE,IP4.ADDRESS device show "$IFNAME" 2>/dev/null || true
