# USV Autonomous Survey Platform — Two-Pi Architecture

Commercial-grade software for an autonomous survey USV built from two
Raspberry Pis:

| Package | Runs on | Role |
|---------|---------|------|
| **`boat_pi/`** | Boat Pi (Raspberry Pi 4/5) | Owns propulsion, navigation, sensors, mission execution and every failsafe. |
| **`screen_pi/`** | Operator Pi with touchscreen | Operator console: link health, map, video, mission upload and mission commands. |

The two Pis talk over ordinary Wi-Fi today and can be moved to **Wi-Fi HaLow
(IEEE 802.11ah)** for roughly 1 km range without changing the application
protocol.

`main.py` is the runtime entry point in **both** folders. All legacy root-level
`src/`, `tests/`, `config/`, `docs/`, `scripts/` and `services/` trees have been
removed; `boat_pi/` and `screen_pi/` are the only deployable projects.

> **One-file guide:** [`COMPLETE_WORKFLOW.md`](COMPLETE_WORKFLOW.md) contains
> the full setup, wireless connection, operating workflow and every command in
> one place. Use it as the field checklist; the documents below add detail.

> **Verification status:** the software is complete and covered by automated
> simulation/integration tests. It has **not** been validated by hardware-in-
> the-loop (HIL) testing on a physical boat or in water in this repository.
> Complete the bench checks in [`docs/HARDWARE_SETUP.md`](docs/HARDWARE_SETUP.md)
> before the first powered test, and perform an attended water trial before
> commercial operation.

---

## 1. Repository Layout

```text
usv/
├── boat_pi/                         # Deploy to the boat Pi
│   ├── main.py                      # SINGLE runtime entry point
│   ├── config/
│   │   ├── default.yaml             # Base configuration
│   │   ├── hardware.yaml            # Bench-verified pins/ports (edit this)
│   │   ├── hardware.yaml.template   # Reference copy
│   │   ├── link.yaml                # Radio link, ports, loss action
│   │   ├── wifi_halow.yaml          # Optional 802.11ah settings
│   │   ├── dgps.yaml                # Optional DGPS/RTK settings
│   │   ├── navigation.yaml          # PID, mission geometry, speed
│   │   ├── mission.yaml             # Mission defaults
│   │   ├── battery.yaml / camera.yaml / safety.yaml
│   │   └── logging.yaml / telemetry.yaml
│   ├── src/usv/                     # Boat application package
│   │   ├── application.py           # Lifecycle / phase orchestration
│   │   ├── cli.py                   # Args + readback-only hardware self-test
│   │   ├── camera/  control/  diagnostics/  gis/
│   │   ├── hal/                     # HAL interfaces, real drivers, simulation
│   │   ├── link/                    # Ground-station link + wire protocol
│   │   ├── logging/  mission/  models/  navigation/
│   │   ├── persistence/             # CSV, SQLite, reports
│   │   ├── safety/                  # Failsafe FSM, watchdogs, link watchdog
│   │   ├── telemetry/               # Local telemetry sender (optional)
│   │   └── ui/                      # Tk GUI, terminal, headless display
│   ├── missions/
│   │   ├── input/                   # Survey boundary KMLs
│   │   ├── inbound/                 # KMLs uploaded by the operator
│   │   ├── planned/                 # Generated lawnmower plans
│   │   └── completed/
│   ├── output/                      # csv/, reports/, video/
│   ├── logs/
│   ├── scripts/
│   │   ├── setup_pi.sh              # One-time Pi bring-up
│   │   ├── start_boat.sh            # systemd entry wrapper
│   │   ├── run_mission.sh           # Convenience mission launcher
│   │   ├── load_mission.py          # Plan preview / KML inspection
│   │   └── deploy.sh                # Copy both packages over SSH
│   ├── services/usv-boat.service
│   └── tests/                       # unit/ + integration/
│
├── screen_pi/                       # Deploy to the operator Pi
│   ├── main.py                      # SINGLE runtime entry point (kiosk/headless)
│   ├── config/
│   │   ├── screen.yaml              # Display, buttons, arming, health
│   │   └── ground_station.yaml      # Link addresses/ports (must match boat)
│   ├── gs/                          # Ground-station model: link, map, video,
│   │                                # mission transfer, recorder
│   ├── gslink/protocol.py           # Vendored copy of the boat wire protocol
│   ├── kiosk/                       # Supervisor, arm gate, input map, UI,
│   │                                # budget, health, watchdog
│   ├── scripts/
│   │   ├── setup_pi.sh
│   │   └── start_screen.sh
│   ├── services/usv-screen.service
│   ├── sync_protocol.py             # Protocol parity check/sync
│   └── tests/
│
├── docs/                            # Detailed operator and engineering docs
├── ruff.toml                        # Shared lint configuration
└── opencode.json
```

---

## 2. Hardware

### Boat Pi

| Component | Specification | Connection |
|-----------|---------------|------------|
| GNSS / DGPS | u-blox F9P-class receiver, RTK capable; DGPS optional | UART `/dev/ttyAMA0` @ 115200 |
| Thrusters | 2× T60 860 KV, CW/CCW | Left ESC → BCM GPIO 12 (physical pin 32), white signal wire |
| | | Right ESC → BCM GPIO 13 (physical pin 33), black signal wire |
| ESC ground | Brown wires | Physical pins 30 and 34 (GND) |
| ESCs | 2× 50 A bidirectional | 1000 µs reverse / 1500 µs neutral / 2000 µs forward @ 50 Hz |
| Battery monitor | INA226 | I²C bus 1, address `0x40`, shunt `0.002 Ω` |
| Camera | Pi Camera Module 3 / HQ | CSI — **optional** |
| Radio | Wi-Fi or Wi-Fi HaLow | `wlan0` / `wlan1` |

Missing DGPS and camera are **skipped, not fatal**. The mission workflow
continues with standard GNSS and without video.

### Screen Pi

| Component | Specification |
|-----------|---------------|
| Display | 7–10" HDMI/DSI touchscreen, 800×480 minimum |
| Radio | Wi-Fi or Wi-Fi HaLow matching the boat |
| Buttons (optional) | `START`, `PAUSE`, `RESUME`, `HOLD`, `RETURN_HOME`, `ABORT` on BCM GPIO |
| Package | `python3-tk`, `python3-pil.imagetk`, `python3-rpi.gpio` |

---

## 3. Quick Start — Simulation (one computer)

Use two terminals from the repository root.

```bash
# Terminal 1 — boat (simulated HAL, no hardware needed)
cd boat_pi
python -m venv venv
# Linux / macOS: source venv/bin/activate
# Windows PowerShell: .\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml \
  --max-steps 80000
```

```bash
# Terminal 2 — screen (headless console)
cd screen_pi
python -m venv venv
# Linux / macOS: source venv/bin/activate
# Windows PowerShell: .\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py --headless --duration 60
```

A full local mission prints `[PHASE 1/6]` … `[PHASE 6/6]`, writes the planned
KML, telemetry CSV, summary CSV and JSON report, and finishes with
`final state: COMPLETED` when all waypoints are reached.

> The shipped `boat_pi/config/link.yaml` requires a live ground station before
> arming (`require_link_before_arm: true`). For a single-process simulation,
> either run the screen kiosk at the same time or temporarily copy the config
> and set `link.enabled: false`.

---

## 4. Production Deployment (layman summary)

Full details, including wiring and bench checks, are in
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and
[`docs/HARDWARE_SETUP.md`](docs/HARDWARE_SETUP.md).

### 4.1 Copy the software

```bash
# From the development machine
scp -r boat_pi   pi@<boat-pi-ip>:/home/pi/usv/
scp -r screen_pi pi@<screen-pi-ip>:/home/pi/usv/
```

### 4.2 Boat Pi — one-time setup

```bash
ssh pi@<boat-pi-ip>
cd /home/pi/usv/boat_pi
sudo bash scripts/setup_pi.sh
sudo reboot
```

After reboot:

```bash
cd /home/pi/usv/boat_pi
python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install -r requirements.txt

# Verify the hardware readback path. This NEVER commands thrust.
python main.py --no-simulate --hardware-test --tolerant-hardware
```

The venv is created with `--system-site-packages` on purpose: `picamera2`,
`lgpio` and `smbus2` come from apt and would otherwise be invisible.

Edit `config/hardware.yaml` with **measured** values before connecting
thrusters: ESC GPIO pins, pulse endpoints, motor invert flags, GNSS port/baud
and battery shunt.

### 4.3 Screen Pi — one-time setup

```bash
ssh pi@<screen-pi-ip>
cd /home/pi/usv/screen_pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_autostart.sh
sudo reboot
```

The shipped `config/ground_station.yaml` already uses discovery, so there is no
address to fill in:

```yaml
ground_station:
  boat_host: "auto"            # learn the boat from its first packet
  bind_ip:   "0.0.0.0"
  telemetry_port: 14550
  command_port:   14551
  file_port:      14552
  video_port:     14560
```

`install_autostart.sh` sets the hostname to `usv-screen`, enables avahi, adds
the **USV Kiosk** and **USV Wi-Fi Setup** desktop icons, and starts the kiosk at
every desktop login. From then on, no terminal is needed on the screen Pi.

Then test:

```bash
cd /home/pi/usv/screen_pi
python main.py --dry-run
python main.py --headless --duration 30
```

### 4.4 Match the radio settings

The boat's `config/link.yaml` and the screen's
`config/ground_station.yaml` **must use the same ports**. The defaults are:

| Direction | Transport | Port |
|-----------|-----------|------|
| Telemetry + events | UDP boat → screen | 14550 |
| Commands + ACKs | UDP screen → boat | 14551 |
| KML file transfer | TCP screen ↔ boat | 14552 |
| Video fragments | UDP boat → screen | 14560 |

Addressing is automatic:

| Device | Reachable as |
|--------|--------------|
| Screen Pi | `usv-screen.local` |
| Boat Pi | `usv-boat.local` |

Both configs use `auto`, so each end learns the other's DHCP address from the
first valid packet. No static IP, router reservation or YAML edit is required.
A literal IPv4 address or a `.local` hostname also works if you prefer to pin
it.

For Wi-Fi HaLow, keep the same ports and change only the interface/addresses
in `boat_pi/config/wifi_halow.yaml` and the `ground_station.yaml`
`*_halow` fields. See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

### 4.5 Install auto-start (no terminal)

```bash
# Boat Pi — hostname usv-boat, avahi, and usv-boat.service
cd /home/pi/usv/boat_pi
sudo bash scripts/install_service.sh

# Screen Pi — hostname usv-screen, avahi, desktop autostart + Wi-Fi shortcut
cd /home/pi/usv/screen_pi
sudo bash scripts/install_autostart.sh
```

Logs:

```bash
journalctl -u usv-boat -f                  # boat boot service
tail -f /home/pi/usv/screen_pi/logs/kiosk.log   # kiosk
```

The boat service runs `scripts/start_boat.sh`; the desktop autostart runs
`scripts/start_screen.sh`. Both ultimately execute `main.py`.

---

## 5. Operator Workflow

The screen Pi is the sole operator interface. The boat runs in ground-station
mode (`python main.py --no-simulate --remote`) and owns the mission.

1. **Power on both Pis.** Connect Screen Pi Wi-Fi with **WI-FI SETUP** (step 0),
   then wait for auto-discovery. The screen shows `LINK UP`, GPS fix/sats/HDOP,
   home location, battery and video (if fitted).
2. **Load the survey.** Select **Spacing (m)**, tap **UPLOAD KML**; after upload
   verification the screen auto-loads the mission and the boat creates waypoints
   at the selected spacing. **LOAD MISSION** can re-plan an uploaded boundary.
   The screen shows real-time WPs created, WP reached, GPS, home, map and camera.
3. **ARM.** Press and **hold START for 1.5 s**. A visible **3 s countdown**
   starts. When it reaches zero the boat arms and begins the mission.
   - Releasing the button **during the 1.5 s hold** cancels the gesture.
   - Releasing **after the hold has completed** does **not** cancel the
     countdown; the gesture already happened.
   - `HOLD`, `ABORT`, `RETURN_HOME`, a link loss, or an active alarm cancels
     the countdown.
4. **Monitor.** The screen shows map/track, camera, battery, GPS/home, waypoint
   progress (created/reached), and link margin/airtime budget.
5. **Intervene at any time.** Safety commands are never gated by the arm
   interlock:

| Command | Effect | Resumable? |
|---------|--------|------------|
| `PAUSE` | Zero thrust, hold position | Yes, with `RESUME` |
| `RESUME` | Continue a paused mission | — |
| `HOLD` | Unconditional stop-in-place | No; requires RTH or ABORT |
| `RETURN_HOME` | Navigate to the acquired home position | Yes, `PAUSE` cancels |
| `ABORT` | Zero thrust and terminate the mission | No |

6. **Mission end.** The boat stops thrust, returns/stops according to policy,
   and writes its telemetry, summary and JSON report. The screen can then
   download the products.

---

## 6. Safety Architecture

### 6.1 Vehicle state machine (boat)

```text
INIT -> SELF_TEST -> READY -> MISSION_LOADED -> MISSION_VALIDATED
     -> HOME_ACQUIRING -> ARMED -> RUNNING
                                  |  ^
                                  v  |
                               PAUSED / DEGRADED
                                  |
                                  v
                    FAILSAFE -> SAFE_HOLD -> RECOVERED
                                  |
                                  +------> RETURNING_HOME
                                  |
                                  +------> ABORTED -> SHUTDOWN
```

The executor also reports `COMPLETED` when the last waypoint is reached.
`SAFE_HOLD` is a zero-thrust stop; `RETURNING_HOME` is used only when the fault
still leaves navigation possible.

### 6.2 Fault responses

| Trigger | Response |
|---------|----------|
| GNSS data stale / fix lost | Failsafe stop (`SAFE_HOLD`), because steering without a fix is unsafe |
| Battery warning (`≤21.0 V`) | Warning / degraded |
| Battery critical (`≤19.5 V`) | `RETURN_HOME` when a home fix exists, otherwise `SAFE_HOLD` |
| Thruster fault | `RETURN_HOME` when navigation is possible |
| Radio link lost | Configured `loss_action`: `safe_hold` (default), `return_home`, or `continue` |
| CPU over-temperature / low storage | Health warning → safe hold |
| Mission timeout | Configured mission limit → stop/return |

The boat never keeps applying the last motor command when the link drops. It
also refuses to arm when `require_link_before_arm: true` and the ground station
has never been seen.

Detailed rationale and review checklist:
[`docs/SAFETY.md`](docs/SAFETY.md).

---

## 7. Configuration

All boat configuration is YAML under `boat_pi/config/`. `hardware.yaml` is
layered over `default.yaml`; enabling `wifi_halow.yaml` overrides the matching
`link`, `video` and `wifi_halow` sections.

| File | Purpose |
|------|---------|
| `default.yaml` | Base schema, GNSS, control, mission, safety, link, video |
| `hardware.yaml` | Measured ESC pins/pulses, serial ports, I²C, compass |
| `link.yaml` | Ground-station address, ports, heartbeat/loss policy, arm gate |
| `wifi_halow.yaml` | Optional HaLow interface, SSID, channel, reduced video rate |
| `dgps.yaml` | Optional DGPS/RTK port and correction-quality limits |
| `navigation.yaml` | PID gains, speed, line spacing, waypoint tolerances |
| `mission.yaml` | Mission geometry defaults |
| `safety.yaml` | Watchdog, sensor and battery thresholds |
| `battery.yaml` | INA226 scaling and thresholds |
| `camera.yaml` | Resolution, FPS, preview/recording |
| `logging.yaml` / `telemetry.yaml` | Structured logging and local telemetry |

Screen configuration:

| File | Purpose |
|------|---------|
| `screen.yaml` | Display (windowed by default, taskbar visible), GPIO buttons, arm hold/countdown, link budget, health, watchdog |
| `ground_station.yaml` | Boat address, ports, ACK policy, video, recording |

Physical buttons are configured in `screen.yaml` as BCM GPIO numbers, e.g.:

```yaml
screen:
  gpio_buttons: "ABORT=27,HOLD=22,RETURN_HOME=23,PAUSE=24,START=25"
```

---

## 8. Testing and Static Analysis

Run each suite from its own package directory.

```bash
# Boat
cd boat_pi
python -m pytest -q
python -m mypy src/usv

# Screen
cd ../screen_pi
python -m pytest -q
python -m mypy

# Shared lint (from repository root)
cd ..
ruff check boat_pi screen_pi

# Protocol parity: the two protocol.py copies must be byte-identical
python screen_pi/sync_protocol.py --check
```

Test strategy, simulation modes and the HIL boundary are described in
[`docs/TESTING.md`](docs/TESTING.md).

---

## 9. Data Products

Written by the boat under `boat_pi/output/`:

| File | Description |
|------|-------------|
| `output/csv/<mission_id>/telemetry.csv` | 1 Hz position, heading, battery |
| `output/csv/<mission_id>/waypoints.csv` | Planned survey waypoints |
| `output/csv/<mission_id>/summary.csv` | Mission totals, home, battery, completion |
| `output/reports/<mission_id>.json` | Full mission report and fault history |
| `missions/planned/<mission_id>.kml` | Planned track for review |
| `missions/inbound/<plan>.kml` | Boundary KML uploaded by the screen |
| `logs/usv.log` | Structured operation log |
| `output/video/` | Recorded camera stream (when enabled) |

The screen records its own telemetry CSV/event log under `screen_pi/output/`
and `screen_pi/logs/`.

---

## 10. Wi-Fi HaLow (up to ~1 km)

The application protocol is unchanged; only the physical interface and link
budget change.

1. Fit a HaLow module (e.g. Morse Micro MM6108 or Newracom NRC7292) on each Pi.
2. Put both interfaces on the same HaLow network with static addresses.
3. Set `wifi_halow.enabled: true` and match `interface`, `ssid`, `password`,
   channel and addresses on both Pis.
4. Reduce video load for HaLow: 3 fps, 320 px wide, quality ≈40, telemetry
   2 Hz, link-loss timeout ≈10 s.
5. Verify with `iw dev` / `iw phy`; the screen link budget must report `OK`
   before arming at distance.

The shipped `wifi_halow.yaml` already contains conservative HaLow values.
See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and
[`docs/RANGE_TEST.md`](docs/RANGE_TEST.md).

---

## 11. Troubleshooting

| Symptom | First checks |
|---------|--------------|
| No GNSS fix | Antenna sky view, UART wiring, baud rate, `min_fix_quality` |
| DGPS never used | `dgps.enabled`, correction port, fix quality ≥2 |
| Thrusters do not arm | Arm gate/link, pre-arm checks, ESC neutral at power-on |
| Link stays DOWN | Matching ports, IPs, firewall, radio association, `ping` |
| Windows console cannot reconnect | Fixed: transient `WSAECONNRESET` no longer kills the RX loop |
| Video not shown | Camera fitted/enabled, `video_port`, Pillow on screen Pi |
| Mission will not load | KML is a closed WGS84 polygon with no self-intersection |
| Battery reads 0 V | `i2cdetect -y 1`, I²C address, shunt resistance |
| ARM countdown cancels | HOLD/ABORT/RTH pressed, link lost, or an active alarm is blocking |

More detail: [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

---

## 12. Engineering Principles

- **SOLID / HAL:** hardware is defined by runtime-checkable protocols; real and
  simulated drivers implement the same contracts. The executor receives its
  dependencies by constructor injection.
- **Dataclasses + type hints** across models, configuration and interfaces.
- **Exception hierarchy:** `USVError` → `HardwareFaultError`,
  `MissionValidationError`, `ConfigError`, `GISError`, …
- **Structured JSON logging** with rotation, tagged by subsystem.
- **Deterministic simulation** and fault-injection tests for the safety paths.
- **Static analysis:** `ruff`, `black` and `mypy`; the shared wire protocol is
  byte-compared between packages.

---

## 13. Documentation

| Document | Contents |
|----------|----------|
| [`docs/README.md`](docs/README.md) | Documentation index and quick links |
| [`docs/HARDWARE_SETUP.md`](docs/HARDWARE_SETUP.md) | Wiring, ESC calibration, sensor bring-up, bench checklist |
| [`docs/SAFETY.md`](docs/SAFETY.md) | State machine, arm interlock, failsafes, review checklist |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Step-by-step Pi deployment, networking, HaLow, systemd |
| [`docs/OPERATIONS.md`](docs/OPERATIONS.md) | Layman operating procedure and emergency actions |
| [`docs/TESTING.md`](docs/TESTING.md) | Test suites, simulation, static analysis, HIL boundary |
| [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) | Symptom → cause → fix table |
| [`docs/RANGE_TEST.md`](docs/RANGE_TEST.md) | Link budget and progressive range-test procedure |

---

## 14. License

Proprietary — for authorized use only.
