# Troubleshooting

Work from the symptom to the smallest check that distinguishes cause from
effect. Do not disable a safety feature to make a symptom disappear.

---

## 1. Boat hardware

| Symptom | Checks | Fix |
|---------|--------|-----|
| No GNSS fix | Antenna sky view, UART wiring, baud, `gpsmon /dev/ttyAMA0`, `min_fix_quality` | Correct wiring/baud; move antenna; wait for cold start |
| GNSS fix drops during mission | Antenna obstruction, multipath, power noise | Reposition antenna, separate from ESC wiring, retest |
| DGPS never used | `dgps.enabled`, correction port, correction timeout, fix quality ≥2 | Enable and wire RTCM corrections; otherwise continue on GNSS |
| Battery reads 0 V | `i2cdetect -y 1`, address `0x40`, shunt value, I²C wiring | Correct address/shunt; re-seat connector |
| Battery voltage wrong under load | Shunt resistance, calibration, wiring drop | Measure with a multimeter and update `shunt_resistance_ohm` |
| Thrusters do not arm | Arm gate/link, pre-arm failures, ESC neutral at power-on | Resolve the reported blocking check; power ESCs after the Pi is at neutral |
| One motor runs backwards | Motor/prop orientation, `motor_invert_*` | Fix invert flags or swap two motor leads |
| Boat turns instead of going straight | Motor direction, differential mixing, trim | Verify both sides produce forward thrust; then retune |
| Thrusters jitter or glitch | PWM backend, ground, power spikes, signal lead routing | Common ground, lgpio backend, separate signal from power |
| Camera missing | CSI cable, Picamera2, `camera.enabled` | Reseat cable; camera is optional and absent is not fatal |

---

## 2. Link and network

| Symptom | Checks | Fix |
|---------|--------|-----|
| Link stays `DOWN` | `ping usv-boat.local`, same SSID, matching ports, firewall | Fix Wi-Fi/firewall; confirm the boat service is running |
| Link `DEGRADED` | RSSI, distance, interference, video bitrate, `iw dev` | Move closer, reduce video, change channel |
| Screen cannot connect after boat restarts | Transient `WSAECONNRESET` used to kill RX loops | Fixed: update both packages; RX loops now survive transient socket errors |
| Commands time out | UDP 14551 blocked, `boat_host: auto` has not learned the boat yet, boat service not running | Wait for the first telemetry packet; check ports/firewall |
| Cannot join Wi-Fi without a terminal | NetworkManager / `nmcli`, adapter, password | Open **USV Wi-Fi Setup**, or use `raspi-config` |
| KML upload fails | TCP 14552 blocked, file > 2 MB, unsafe filename, SHA mismatch | Check size/name, firewall, retry |
| Video missing | Camera enabled, UDP 14560, Pillow on screen, bandwidth | Enable camera/Pillow; lower fps/quality |
| Video lags on HaLow | Bitrate too high | 3 fps, 320 px wide, quality ≈40 |
| Arming blocked by link margin | Budget report / RSSI | Improve link; do not bypass the gate |
| Boat arms only when screen is running | `require_link_before_arm: true` | Expected. Start the screen, or change policy deliberately for unattended use |

### Windows development console

If the screen process is started before the boat, Windows may raise
`WSAECONNRESET` on a UDP socket. Both link modules now disable/ignore that
error, so the RX loop survives. If an older copy still wedges, restart the
console after the boat is up, and update to the current code.

---

## 3. Mission / planning

| Symptom | Checks | Fix |
|---------|--------|-----|
| `No .kml files` | `missions/input/`, `--kml-dir` | Place a KML or pass `--boundary` |
| KML rejected | Closed polygon, self-intersection, WGS84, ring order | Repair the polygon in a GIS tool |
| Plan has too few/many lines | `line_spacing_m`, boundary size, `boundary_margin_m` | Adjust spacing/margin; preview with `load_mission.py` |
| Mission stops early | `--max-steps`, battery, GNSS, fault, timeout | Raise steps for long missions; review event log |
| Pre-arm fails `link:NEVER_SEEN` | No screen contact yet | Start screen + boat together, or disable link deliberately in a test config |
| Pre-arm fails battery | Voltage below critical, shunt wrong | Charge/replace pack; verify monitor |
| Boat does not return home | No valid home, GNSS lost, `loss_action` downgraded | Check home acquisition and fix quality; `SAFE_HOLD` is expected when navigation is impossible |

---

## 4. Screen / kiosk

| Symptom | Checks | Fix |
|---------|--------|-----|
| `could not open a window` | `DISPLAY`, X/Wayland, permissions | Run in a graphical session or use `--headless` |
| Tk missing | `python3 -c "import tkinter"` | `sudo apt install python3-tk` |
| Buttons do nothing | `--use-gpio`, `gpio_buttons`, BCM numbering, pull-ups | Enable GPIO, correct mapping, check wiring |
| Buttons double-fire | Debounce too short, noise | Increase `button_debounce_ms` (≥15 ms) |
| START does nothing | Link down/degraded, stale telemetry, no mission, alarm | Read the block reason on screen |
| Countdown cancels itself | HOLD/ABORT/RTH, link loss or alarm | Resolve the active alarm/link issue |
| Kiosk restarts repeatedly | UI watchdog, process crash, display hang | Check `logs/kiosk.log`; investigate the root cause |
| Kiosk never starts after boot | Desktop auto-login/autostart entry, `DISPLAY`, session login | Run `sudo bash scripts/install_autostart.sh` (it enables auto-login), then reboot; or start it from the **USV Kiosk** desktop icon |
| Manual control stops by itself | `manual_command_timeout_s`, console heartbeat, link | Keep the kiosk running; press TAKE MANUAL again after a timeout |
| Manual buttons do nothing | Boat not in `MANUAL`, link down, boat limits | Press TAKE MANUAL first; check link and event log |
| Config rejected at startup | Invalid hold/countdown/debounce, missing paired config | Follow the error message; fix the named value/path |

---

## 5. Data and logs

| Symptom | Checks | Fix |
|---------|--------|-----|
| No telemetry CSV | `--out-dir`, disk space, mission started | Check path/permissions; verify mission reached RUNNING |
| No JSON report | Mission crashed before finalisation | Check traceback/log; report is written on normal/abort paths |
| SQLite locked | Two processes writing the same DB | Run one boat process per mission directory |
| Logs fill the disk | Retention configuration | Rotate/clean `logs/`; keep enough free space |
| Timestamps wrong | Pi clock/NTP | `timedatectl`, enable NTP |

Useful commands:

```bash
cd /home/pi/usv/boat_pi
tail -f logs/usv.log
ls -R output/csv output/reports missions/planned

cd /home/pi/usv/screen_pi
tail -f logs/kiosk.log
journalctl -u usv-screen -f        # only if the optional systemd unit is used
ls -R output logs missions/inbound
```

---

## 6. Diagnostic commands

```bash
# Boat
python main.py --simulate --hardware-test
python main.py --no-simulate --hardware-test --tolerant-hardware
python main.py --simulate --headless --boundary missions/input/sample_survey.kml --max-steps 80000

# Screen
python main.py --dry-run
python main.py --headless --duration 30

# Repository
python screen_pi/sync_protocol.py --check
cd boat_pi && python -m pytest -q
cd ../screen_pi && python -m pytest -q
```

When asking for help, include:

- the command that failed
- the full traceback or log excerpt
- `python --version` and OS
- config snippets with secrets removed
- whether the boat was simulated or real hardware
