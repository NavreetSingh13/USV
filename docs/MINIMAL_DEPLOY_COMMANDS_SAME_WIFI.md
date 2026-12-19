# Minimal deployment commands (same Wi-Fi test, no hardcoded addresses)

## Network (current test)
- Connect BOTH Pis to the same Wi-Fi network (same SSID/router).
- Do NOT hardcode IPs. Configs use `boat_host: "auto"` (screen discovers boat from telemetry).
- Keep ports identical on both Pis: UDP 14550 telemetry, UDP 14551 commands, TCP 14552 KML upload, UDP 14560 video.
- If auto-discovery is blocked on your router, start screen with `--boat-ip=<BOAT_IP>` or set `boat_host` in `screen-pi/config/ground_station.yaml`.

## Boat Pi (copy `boat-pi/` folder to the boat Pi)
```bash
cd ~/usv/boat-pi
chmod +x main.py scripts/*.sh
# Real hardware run (GPS on /dev/ttyAMA0 per wiring, ESC PWM on GPIO12 left / GPIO13 right)
./scripts/start_boat.sh --no-simulate --remote --headless
```

## Screen Pi (copy `screen-pi/` folder to the screen Pi)
```bash
cd ~/usv/screen-pi
chmod +x main.py scripts/*.sh
# Normal UI (auto-discovers boat). Optional: --boat-ip=<BOAT_IP>
./scripts/start_screen.sh
```

## Operation (no manual file running beyond the start command/service)
1. Power/connect both Pis to the same Wi-Fi.
2. Start boat first, then screen (or use installed services).
3. On Screen UI confirm LINK UP (telemetry updating). Video may show NO CAMERA FEED (camera skipped).
4. Upload real KML from Screen UI (UPLOAD KML) - screen uploads over TCP 14552 and sends LOAD_MISSION.
5. Press START - screen sends START; boat validates mission/link/pre-arm, acquires GPS home, arms, and outputs ESC PWM (GPIO12/13).
6. Use HOLD / RESUME / RETURN HOME / ABORT as needed. Manual control available from UI.

## Quick checks
```bash
# Boat Pi
ip -4 addr show wlan0
ss -lunp | grep -E '14550|14551|14560'
ss -ltnp | grep 14552

# Screen Pi
ip -4 addr show wlan0
# in UI: LINK should become UP when boat telemetry arrives
```

## Notes
- GPS wiring (boat): VCC->pin2(5V), RX->pin8(TX), TX->pin10(RX), GND->pin6(GND) => /dev/ttyAMA0 (configured in boat config).
- ESC wiring (boat): Left signal GPIO12 (pin32), Right signal GPIO13 (pin33), grounds pin30/34. ESCs must be powered from battery/BEC as per hardware; software sends neutral then PWM.
- `--simulate` must NOT be used for real motor/GPS tests.

