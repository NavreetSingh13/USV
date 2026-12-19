#!/usr/bin/env bash
# Boat Pi: optional Wi-Fi client profile (only for hotspot mode).
# NOT needed for same-Wi-Fi DHCP test.
#
# Required env vars to configure:
#   USV_HOTSPOT_SSID
#   USV_HOTSPOT_PSK
#   USV_BOAT_IP_CIDR (e.g. <boat_ip>/24)  OR leave empty to use DHCP
# Optional:
#   USV_WIFI_IFACE (default wlan0)
#   USV_NET_CON    (default usv-network)

set -euo pipefail

IFNAME="${USV_WIFI_IFACE:-wlan0}"
CON_NAME="${USV_NET_CON:-usv-network}"
SSID="${USV_HOTSPOT_SSID:-}"
PSK="${USV_HOTSPOT_PSK:-}"
IP_CIDR="${USV_BOAT_IP_CIDR:-${USV_BOAT_IP:-}}"

log() { echo "[usv-network] $*"; }

if [[ -z "$SSID" || -z "$PSK" ]]; then
  log "No hotspot SSID/PSK configured; skipping (same-Wi-Fi DHCP mode)."
  exit 0
fi

if ! command -v nmcli >/dev/null 2>&1; then
  log "nmcli not found; install NetworkManager first"
  exit 1
fi

nmcli radio wifi on >/dev/null 2>&1 || true

IP_ARGS=(ipv4.method auto)
if [[ -n "$IP_CIDR" ]]; then
  IP_ARGS=(ipv4.method manual ipv4.addresses "$IP_CIDR" ipv4.never-default no)
fi

if nmcli -t -f NAME connection show | grep -Fxq "$CON_NAME"; then
  log "updating existing connection $CON_NAME"
  nmcli connection modify "$CON_NAME" \
    connection.interface-name "$IFNAME" \
    802-11-wireless.mode infrastructure \
    802-11-wireless.ssid "$SSID" \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "$PSK" \
    "${IP_ARGS[@]}" \
    ipv6.method ignore \
    connection.autoconnect yes \
    connection.autoconnect-priority 100
else
  log "creating connection $CON_NAME ($SSID on $IFNAME)"
  nmcli connection add type wifi ifname "$IFNAME" con-name "$CON_NAME" \
    ssid "$SSID" \
    802-11-wireless.mode infrastructure \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "$PSK" \
    "${IP_ARGS[@]}" \
    ipv6.method ignore \
    connection.autoconnect yes \
    connection.autoconnect-priority 100
fi

nmcli --wait 20 connection up "$CON_NAME" ifname "$IFNAME" || true
log "network profile applied (connect will occur when SSID is available)"
