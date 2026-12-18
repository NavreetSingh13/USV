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
# Internet uplink should be on a DIFFERENT interface (eth0 or USB Wi-Fi adapter).
# This hotspot uses wlan0 and is set never-default so it does not steal the
# default route from the internet interface.

set -euo pipefail

IFNAME="${USV_HOTSPOT_IFACE:-wlan0}"
CON_NAME="${USV_HOTSPOT_CON:-usv-hotspot}"
SSID="${USV_HOTSPOT_SSID:-USV_NETWORK}"
PSK="${USV_HOTSPOT_PSK:-USVNetwork2026}"
IP_CIDR="${USV_SCREEN_IP:-192.168.50.10/24}"

log() { echo "[usv-hotspot] $*"; }
warn() { echo "[usv-hotspot] WARNING: $*" >&2; }

if ! command -v nmcli >/dev/null 2>&1; then
  log "nmcli not found; install NetworkManager first"
  exit 1
fi

# Check hardware capability for concurrent AP+STA on same radio
check_concurrent_ap_sta() {
  if command -v iw >/dev/null 2>&1; then
    local phy
    phy=$(iw dev | grep -m1 phy | awk '{print $2}')
    if [ -n "$phy" ]; then
      # Check if this phy supports concurrent AP+STA
      if iw phy "$phy" info 2>/dev/null | grep -q "valid interface combinations:"; then
        local combos
        combos=$(iw phy "$phy" info 2>/dev/null | grep -A 10 "valid interface combinations:")
        if echo "$combos" | grep -qE '#\{ AP \} <= 1.*#\{ STA \} <= 1' && echo "$combos" | grep -qE 'total <= 2'; then
          log "Hardware supports concurrent AP+STA on same radio"
          return 0
        fi
      fi
    fi
  fi
  return 1
}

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

# Check if the hotspot interface is currently in use as a Wi-Fi client
ACTIVE_WIFI="$(nmcli -t -f NAME,TYPE,DEVICE connection show --active 2>/dev/null | grep ":802-11-wireless:${IFNAME}$" | cut -d: -f1 | grep -vFx "$CON_NAME" | head -n 1 || true)"

if [ -n "$ACTIVE_WIFI" ]; then
  # Check if hardware supports concurrent AP+STA
  if check_concurrent_ap_sta; then
    log "Hardware supports concurrent AP+STA - attempting to start hotspot alongside '$ACTIVE_WIFI'"
    # Try to start hotspot; NM will create virtual interface if supported
  else
    log "WARNING: $IFNAME is in use by Wi-Fi client '$ACTIVE_WIFI'."
    log "Raspberry Pi built-in WiFi does NOT reliably support concurrent AP+STA mode."
    log ""
    log "RECOMMENDED SOLUTIONS (pick one):"
    log "  1. Connect Screen Pi internet via ETHERNET (eth0) - BEST reliability"
    log "  2. Use a USB Wi-Fi adapter for internet, keep wlan0 for USV_NETWORK hotspot"
    log "  3. Use a USB Wi-Fi adapter that supports concurrent AP+STA (e.g. RTL8812AU, MT7612U)"
    log ""
    log "Leaving existing Wi-Fi client active; hotspot will NOT be started now."
    log "To force hotspot (may break internet): nmcli connection up $CON_NAME"
    exit 0
  fi
fi

# --wait lets NetworkManager settle during boot; retry once for slow radios.
if ! nmcli --wait 30 connection up "$CON_NAME" ifname "$IFNAME"; then
  log "first activation failed, retrying in 5s..."
  sleep 5
  nmcli --wait 30 connection up "$CON_NAME" ifname "$IFNAME"
fi

log "hotspot active: SSID=$SSID IP=$IP_CIDR"
nmcli -g GENERAL.STATE,IP4.ADDRESS device show "$IFNAME" 2>/dev/null || true

# Verify internet connectivity is preserved on other interfaces
INTERNET_IFACES=$(nmcli -t -f DEVICE,TYPE,STATE device status 2>/dev/null | grep -E '(ethernet|wifi):connected' | grep -v "^${IFNAME}:" | cut -d: -f1 || true)
if [ -n "$INTERNET_IFACES" ]; then
  log "Internet interface(s) active: $INTERNET_IFACES"
else
  warn "No internet interface detected. Connect ethernet or USB Wi-Fi for internet access."
fi
