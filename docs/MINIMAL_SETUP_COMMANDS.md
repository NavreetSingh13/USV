# Minimal setup commands (Screen Pi + Boat Pi)

These are the exact minimal commands to establish communication over the Screen Pi hotspot.

## Network (real, fixed)

- Hotspot SSID: `USV_NETWORK`
- Hotspot password: `USVNetwork2026`
- Screen Pi (hotspot gateway): `192.168.50.10/24`
- Boat Pi (static client): `192.168.50.20/24`

Ports (must match configs on both Pis):
- UDP telemetry: `14550` (boat -> screen)
- UDP commands:  `14551` (screen -> boat)
- TCP KML/files: `14552` (screen -> boat)
- UDP video:     `14560` (boat -> screen)

---

## 1) Screen Pi (run once)

Connect the Screen Pi to internet (ethernet recommended, or a second Wi-Fi) before/after this as needed.

```bash
cd ~/usv/screen_pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_autostart.sh
sudo reboot
```

What this does (automatic on every boot):
- Creates/repairs hotspot `USV_NETWORK` with static IP `192.168.50.10` (`usv-hotspot.service`).
- Starts the kiosk on login (`~/.config/autostart/usv-kiosk.desktop`).

Manual check (optional):
```bash
nmcli -t -f NAME,DEVICE connection show --active
ip -4 addr show wlan0
# expect 192.168.50.10/24 on wlan0 and SSID USV_NETWORK active
```

---

## 2) Boat Pi (run once)

```bash
cd ~/usv/boat_pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_service.sh
sudo reboot
```

What this does (automatic on every boot):
- Configures Wi-Fi client for `USV_NETWORK` with static IP `192.168.50.20` (`usv-network.service`).
- Starts the boat stack in remote/headless mode (`usv-boat.service`, runs `start_boat.sh --remote --headless`).

Manual check (optional):
```bash
nmcli -t -f NAME,DEVICE connection show --active
ip -4 addr show wlan0
# expect 192.168.50.20/24 on wlan0 and connected to USV_NETWORK
ping -c 2 192.168.50.10
```

---

## 3) Bring-up (every time, no commands needed)

1. Power on Screen Pi (hotspot comes up automatically).
2. Power on Boat Pi (it auto-joins `USV_NETWORK` and gets `192.168.50.20` automatically).
3. Boat service auto-starts: `usv-boat.service` (remote/headless).
4. Screen kiosk auto-starts.

If you ever need to start manually (debug only):
```bash
# Screen Pi
cd ~/usv/screen_pi
./scripts/start_screen.sh

# Boat Pi
cd ~/usv/boat_pi
./scripts/start_boat.sh --remote --headless
```

---

## 4) Verify communication

On Screen Pi:
```bash
ping -c 2 192.168.50.20
```

On Boat Pi:
```bash
ping -c 2 192.168.50.10
sudo ss -lunp | grep -E '14550|14551|14560'
sudo ss -ltnp | grep 14552
```

Firewall (only if enabled): allow UDP `14550,14551,14560` and TCP `14552`.

---

## 5) Operator flow (real data only)

1. Confirm the Screen Pi shows the boat link as connected (telemetry updating).
2. Upload the real KML mission from the Screen Pi (KML is sent over TCP `14552`; Screen auto-sends `LOAD_MISSION`).
3. Press **START** on Screen Pi.
   - Screen sends `START` (UDP `14551`).
   - Boat receives `START`, loads/checks mission, acquires home, runs pre-arm checks, then arms.
4. Camera feed: boat publishes camera/video to Screen Pi on UDP `14560` (requires camera enabled and working on Boat Pi).

Important:
- Do **not** run with `--simulate` for real operation.
- Boat must be started with `--remote` for Screen Pi commands to be accepted.
- START will be rejected unless a mission is loaded and the link/health checks pass.
