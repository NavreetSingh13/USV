#!/usr/bin/env bash
# Screen Pi: Auto-detect and configure internet uplink interface.
#
# This script runs at boot and on setup to ensure internet connectivity
# on an interface DIFFERENT from the USV hotspot (wlan0).
#
# Priority order for internet:
#   1. Ethernet (eth0) - most reliable
#   2. USB Wi-Fi adapter (wlan1, wlan2, etc.) - if not used for hotspot
#   3. Built-in wlan0 ONLY if concurrent AP+STA is supported (rare on Pi)
#
# Hotspot mode (optional) uses a configured interface; same-Wi-Fi test does not require hotspot.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$HERE")"

log() { echo "[usv-internet] $*"; }
warn() { echo "[usv-internet] WARNING: $*" >&2; }

if ! command -v nmcli >/dev/null 2>&1; then
  log "nmcli not found; install NetworkManager first"
  exit 1
fi

HOTSPOT_IFACE="${USV_HOTSPOT_IFACE:-wlan0}"

# Function to check if an interface supports being the internet uplink
can_be_internet_uplink() {
  local iface="$1"

  # Must exist
  if ! ip link show "$iface" >/dev/null 2>&1; then
    return 1
  fi

  # Must not be the hotspot interface (unless concurrent AP+STA supported)
  if [ "$iface" = "$HOTSPOT_IFACE" ]; then
    # Check concurrent AP+STA support
    if command -v iw >/dev/null 2>&1; then
      local phy
      phy=$(iw dev 2>/dev/null | grep -B1 "$iface" | grep phy | awk '{print $2}' | head -1)
      if [ -n "$phy" ]; then
        local combos
        combos=$(iw phy "$phy" info 2>/dev/null | grep -A 10 "valid interface combinations:" || true)
        if echo "$combos" | grep -qE '#\{ AP \} <= 1.*#\{ STA \} <= 1' && echo "$combos" | grep -qE 'total <= 2'; then
          log "Interface $iface supports concurrent AP+STA, can be used for both"
          return 0
        fi
      fi
    fi
    return 1
  fi

  # Must be ethernet or wifi
  local type
  type=$(nmcli -t -f DEVICE,TYPE device status 2>/dev/null | grep "^${iface}:" | cut -d: -f2 || true)
  if [ "$type" = "ethernet" ] || [ "$type" = "wifi" ]; then
    return 0
  fi

  return 1
}

# Find the best internet uplink interface
find_internet_uplink() {
  # Priority 1: Ethernet (eth0, eth1, enx*, enp*)
  for iface in $(ip -o link show 2>/dev/null | grep -E '(eth|enx|enp)[0-9]' | awk -F': ' '{print $2}' | awk '{print $1}'); do
    if can_be_internet_uplink "$iface"; then
      echo "$iface"
      return 0
    fi
  done

  # Priority 2: USB Wi-Fi adapters (wlan1, wlan2, etc. - not wlan0)
  for iface in $(ip -o link show 2>/dev/null | grep 'wlan[1-9]' | awk -F': ' '{print $2}' | awk '{print $1}' | sort -V); do
    if can_be_internet_uplink "$iface"; then
      echo "$iface"
      return 0
    fi
  done

  # Priority 3: wlan0 ONLY if concurrent AP+STA supported
  if can_be_internet_uplink "$HOTSPOT_IFACE"; then
    echo "$HOTSPOT_IFACE"
    return 0
  fi

  return 1
}

# Configure the internet uplink connection
configure_uplink() {
  local iface="$1"
  local con_name="usv-internet-${iface}"

  log "Configuring internet uplink on $iface (connection: $con_name)"

  # Check if connection already exists
  if nmcli -t -f NAME connection show | grep -Fxq "$con_name"; then
    log "Updating existing connection $con_name"
    nmcli connection modify "$con_name" \
      connection.interface-name "$iface" \
      connection.autoconnect yes \
      connection.autoconnect-priority 50 \
      ipv4.method auto \
      ipv6.method auto || true
  else
    log "Creating new connection $con_name on $iface"
    local type
    type=$(nmcli -t -f DEVICE,TYPE device status 2>/dev/null | grep "^${iface}:" | cut -d: -f2 || true)

    if [ "$type" = "ethernet" ]; then
      nmcli connection add type ethernet ifname "$iface" con-name "$con_name" \
        connection.autoconnect yes \
        connection.autoconnect-priority 50 \
        ipv4.method auto \
        ipv6.method auto
    elif [ "$type" = "wifi" ]; then
      # For Wi-Fi, we need SSID - create a template that user must configure
      nmcli connection add type wifi ifname "$iface" con-name "$con_name" \
        connection.autoconnect yes \
        connection.autoconnect-priority 50 \
        ipv4.method auto \
        ipv6.method auto \
        802-11-wireless.mode infrastructure \
        wifi-sec.key-mgmt wpa-psk
      log "Wi-Fi connection $con_name created but needs SSID/password."
      log "Run: nmcli connection modify $con_name 802-11-wireless.ssid '<SSID>' wifi-sec.psk '<PASSWORD>'"
    else
      warn "Unknown interface type for $iface, skipping"
      return 1
    fi
  fi

  # Activate the connection
  log "Activating internet uplink $con_name"
  if nmcli --wait 20 connection up "$con_name" ifname "$iface"; then
    log "Internet uplink active on $iface"
    nmcli -g GENERAL.STATE,IP4.ADDRESS device show "$iface" 2>/dev/null || true
    return 0
  else
    warn "Failed to activate internet uplink on $iface (may need Wi-Fi credentials)"
    return 1
  fi
}

# Main logic
log "Detecting internet uplink interface (excluding hotspot on $HOTSPOT_IFACE)..."

INTERNET_IFACE=$(find_internet_uplink || true)

if [ -n "${INTERNET_IFACE:-}" ]; then
  log "Found internet uplink interface: $INTERNET_IFACE"
  configure_uplink "$INTERNET_IFACE"
else
  warn "No suitable internet uplink interface found."
  warn "Please connect ethernet or a USB Wi-Fi adapter."
  warn "Then run this script again or reboot."
  exit 1
fi

# Verify the default route goes through the internet interface (not hotspot)
DEFAULT_ROUTE_IFACE=$(ip route show default 2>/dev/null | head -1 | awk '{print $5}' || true)
if [ -n "$DEFAULT_ROUTE_IFACE" ] && [ "$DEFAULT_ROUTE_IFACE" != "$HOTSPOT_IFACE" ]; then
  log "Default route correctly via $DEFAULT_ROUTE_IFACE (internet)"
elif [ "$DEFAULT_ROUTE_IFACE" = "$HOTSPOT_IFACE" ]; then
  warn "Default route incorrectly points to hotspot interface ($HOTSPOT_IFACE)"
  warn "This will break internet access. Check 'ip route' and nmcli connection priorities."
else
  warn "No default route found - internet may not work"
fi

log "Internet uplink setup complete"
