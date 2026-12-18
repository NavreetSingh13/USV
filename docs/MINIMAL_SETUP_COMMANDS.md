# Minimal setup commands (Screen Pi + Boat Pi)

## What this does (automatic after setup)

- **Screen Pi** connects to the internet via **ethernet (eth0)** or a **USB Wi-Fi adapter** (wlan1, wlan2, etc.)
- **Screen Pi** also creates hotspot **`USV_NETWORK`** on **wlan0** (WPA2) with fixed IP `192.168.50.10/24`
- **Boat Pi** automatically joins **`USV_NETWORK`** on boot and gets fixed static IP `192.168.50.20/24`
- **Boat Pi** starts the USV stack in remote/headless mode on boot
- **Screen Pi** starts the kiosk (autostart install) on boot
- After link is up: boat sends camera/video + telemetry to screen; screen uploads KML and sends commands (START arms the boat)

**No dummy/simulated data is used. Do not run with `--simulate`.**

## Critical: Raspberry Pi WiFi Hardware Limitation

> **Raspberry Pi built-in WiFi (Pi 3/4/5) does NOT reliably support concurrent AP+STA mode.**
> You CANNOT use the same wlan0 for both internet client AND hotspot simultaneously.
> 
> **You MUST use one of these configurations:**
> 1. **Ethernet (eth0) for internet + wlan0 for USV_NETWORK hotspot** ← **RECOMMENDED (most reliable)**
> 2. **USB Wi-Fi adapter for internet (wlan1) + wlan0 for USV_NETWORK hotspot**
> 3. **Two USB Wi-Fi adapters** (one for AP, one for STA)

## Fixed network (real values)

- Hotspot SSID: `USV_NETWORK`
- Hotspot password: `USVNetwork2026`
- Screen Pi hotspot IP (gateway on USV link): `192.168.50.10/24` (on wlan0)
- Boat Pi static IP: `192.168.50.20/24` (on wlan0)

Ports (same on both Pis):
- UDP `14550` boat -> screen telemetry
- UDP `14551` screen -> boat commands
- TCP `14552` screen -> boat KML/file upload
- UDP `14560` boat -> screen video

---

## 1) Screen Pi (run once)

```bash
cd ~/usv/screen-pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_autostart.sh
```

**Connect Screen Pi to internet (REQUIRED - choose ONE):**

**Option A: Ethernet (BEST - most reliable)**
```bash
# Just plug in ethernet cable. That's it.
# The usv-internet.service will auto-detect and configure eth0 on every boot.
```

**Option B: USB Wi-Fi adapter**
```bash
# 1. Plug in USB Wi-Fi adapter (appears as wlan1, wlan2, etc.)
# 2. Configure it (one-time):
nmcli device wifi list ifname wlan1
nmcli device wifi connect "<YOUR_INTERNET_SSID>" password "<PASSWORD>" ifname wlan1
# 3. The usv-internet.service will auto-connect on every boot.
```

**Option C: Desktop GUI**
- Use the "USV Wi-Fi Setup" shortcut on desktop
- Connect to your internet Wi-Fi on the USB adapter (NOT wlan0)
- Keep wlan0 reserved for USV_NETWORK hotspot

Reboot:
```bash
sudo reboot
```

---

## 2) Boat Pi (run once)

```bash
cd ~/usv/boat-pi
sudo bash scripts/setup_pi.shh
sudo bash scripts/install_service.sh
sudo reboot
```

---

## 3) Normal power-on (no commands needed)

1. **Power on Screen Pi**. It brings up:
   - Hotspot `USV_NETWORK` on wlan0 (`usv-hotspot.service`)
   - Internet on eth0 or USB Wi-Fi (`usv-internet.service`)
   - Kiosk autostart (`install_autostart.sh`)
2. **Ensure Screen Pi has internet** (ethernet plugged in or USB Wi-Fi connected)
3. **Power on Boat Pi**. It auto-connects to `USV_NETWORK` and gets `192.168.50.20` (`usv-network.service`), then starts the boat stack (`usv-boat.service`, remote/headless).
4. Wait for telemetry/link to show connected on the Screen Pi.

---

## 4) Quick verification (only if needed)

On Screen Pi:
```bash
# Check active connections
nmcli -t -f NAME,DEVICE connection show --active

# Hotspot should be on wlan0
ip -4 addr show wlan0          # expect 192.168.50.10/24

# Internet should be on eth0 or wlan1
ip -4 addr show eth0           # or wlan1

# Test boat connectivity
ping -c 2 192.168.50.20

# Test internet
ping -c 2 8.8.8.8
```

On Boat Pi:
```bash
nmcli -t -f NAME,DEVICE connection show --active
ip -4 addr show wlan0          # expect 192.168.50.20/24
ping -c 2 192.168.50.10
ss -lunp | grep -E '14550|14551|14560'
ss -ltnp | grep 14552
```

If a firewall is enabled, allow UDP `14550,14551,14560` and TCP `14552`.

---

## 5) Mission / camera / start (real operation)

1. Confirm link is connected (telemetry updating on Screen Pi).
2. Upload the real KML from Screen Pi (UI upload). Screen uploads over TCP `14552` and sends `LOAD_MISSION`.
3. Press **START** on Screen Pi. Screen sends `START` (UDP `14551`); boat validates mission + link/pre-arm checks, then arms and runs.
4. Camera feed is streamed from boat to screen on UDP `14560` (camera must be connected/enabled on Boat Pi).

Manual debug start only (not needed in normal use):
```bash
# Screen Pi
cd ~/usv/screen-pi && ./scripts/start_screen.sh

# Boat Pi
cd ~/usv/boat-pi && ./scripts/start_boat.sh --remote --headless
```

---

## Troubleshooting

**Hotspot not starting?**
```bash
journalctl -u usv-hotspot -f
# Check if wlan0 is being used for internet
nmcli device status
```

**No internet on Screen Pi?**
```bash
journalctl -u usv-internet -f
# Check interfaces
ip link show
# Manually configure if needed
nmcli device wifi connect "<SSID>" password "<PASS>" ifname wlan1
```

**Boat Pi not connecting?**
```bash
# On Boat Pi
journalctl -u usv-network -f
nmcli device wifi list ifname wlan0
# Should see USV_NETWORK
```

**Using USB Wi-Fi that supports concurrent AP+STA?**
If you have a USB adapter with Realtek RTL8812AU/RTL8821CU or MediaTek MT7612U that supports concurrent AP+STA, the scripts will auto-detect and allow using it for both. But this is NOT the built-in Pi WiFi.
