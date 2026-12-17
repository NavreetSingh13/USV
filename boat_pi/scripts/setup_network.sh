#!/usr/bin/env bash
# Boat Pi: ensure Wi-Fi client profile for Screen Pi hotspot (USV_NETWORK).
# Assigns a real static IP to the boat so the screen can reach it deterministically.
#
# Real values (match screen hotspot):
#   SSID:     USV_NETWORK
#   PSK:      USVNetwork2026
#   Screen:   192.168.50.10/24  (hotspot gateway)
#   Boat:     192.168.50.20/24  (this device)
#
# Idempotent: safe to run on every boot.
set -euo pipefail

IFNAME="${USV_WIFI_IFACE:-wlan0}"
CON_NAME="${USV_NET_CON:-usv-network}"
SSID="${USV_HOTSPOT_SSID:-USV_NETWORK}"
PSK="${USV_HOTSPOT_PSK:-USVNetwork2026}"
IP_CIDR="${USV_BOAT_IP:-192.168.50.20/24}"

log() { echo "[usv-network] $*"; }

if ! command -v nmcli >/dev/null 2>&1; then
  log "nmcli not found; install NetworkManager first"
  exit 1
fi

nmcli radio wifi on >/dev/null 2>&1 || true

if nmcli -t -f NAME connection show | grep -Fxq "$CON_NAME"; then
  log "updating existing connection $CON_NAME"
  nmcli connection modify "$CON_NAME" \
    connection.interface-name "$IFNAME" \
    802-11-wireless.mode infrastructure \
    802-11-wireless.ssid "$SSID" \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "$PSK" \
    ipv4.method manual \
    ipv4.addresses "$IP_CIDR" \
    ipv4.never-default yes \
    ipv6.method ignore \
    connection.autoconnect yes \
    connection.autoconnect-priority 100
else
  log "creating connection $CON_NAME ($SSID on $IFNAME)"
  nmcli connection add type wifi ifname "$IFNAME" con-name "$CON_NAME" autoconnect yes ssid "$SSID" \
    802-11-wireless.mode infrastructure \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "$PSK" \
    ipv4.method manual \
    ipv4.addresses "$IP_CIDR" \
    ipv4.never-default yes \
    ipv6.method ignore \
    connection.autoconnect-priority 100
fi

# Try to bring up now (will succeed when screen hotspot is in range).
if nmcli --wait 20 connection up "$CON_NAME" ifname "$IFNAME"; then
  log "connected to $SSID with $IP_CIDR"
else
  log "not connected yet (screen hotspot may be off). NM will autoconnect when available."
fi

nmcli -g GENERAL.STATE,IP4.ADDRESS device show "$IFNAME" 2>/dev/null || true
