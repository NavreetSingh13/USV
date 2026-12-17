# Complete USV Workflow — Setup, Wireless Link, Operation and Commands

This is the **one file** to follow from a blank microSD card to an autonomous
mission. It covers both Raspberry Pis, the wireless connection between them,
every command, the full operating workflow, testing and troubleshooting.

The system is **navigation-only**. It has **no E-stop switch and no echo
sounder / depth sensor**; those features were removed completely. Drive power is
cut at the battery/master switch in an emergency.

> **Verification status:** the software is complete and passes its automated
> simulation, integration, lint and type checks. It has **not** been validated
> on physical hardware or in water. Complete the bench checks below and an
> attended water trial before commercial use.

---

## Contents

1. [What you are building](#1-what-you-are-building)
2. [Bill of materials and wiring](#2-bill-of-materials-and-wiring)
3. [Flash both Pis](#3-flash-both-pis)
4. [Connect the two Pis wirelessly](#4-connect-the-two-pis-wirelessly)
5. [Install the software](#5-install-the-software)
6. [Configure the radio link](#6-configure-the-radio-link)
7. [Bench verification](#7-bench-verification)
8. [The complete operating workflow](#8-the-complete-operating-workflow)
9. [Every command in one place](#9-every-command-in-one-place)
10. [Wi-Fi HaLow for ~1 km](#10-wi-fi-halow-for-1-km)
11. [Automated testing and static analysis](#11-automated-testing-and-static-analysis)
12. [Troubleshooting](#12-troubleshooting)
13. [Safety rules and final verdict](#13-safety-rules-and-final-verdict)

---

## 1. What you are building

Two independent programs, each with a single runtime entry point:

| Folder | Runs on | Role | Entry point |
|--------|---------|------|-------------|
| `boat_pi/` | Boat Raspberry Pi | Owns propulsion, navigation, GNSS, battery monitoring, mission execution and all failsafes | `boat_pi/main.py` |
| `screen_pi/` | Operator Raspberry Pi + touchscreen | Operator console: link health, map, video, mission upload and mission commands | `screen_pi/main.py` |

In normal autonomous operation the boat never receives throttle or steering
values over the radio. The screen sends only high-level verbs: `START`,
`PAUSE`, `RESUME`, `HOLD`, `RETURN_HOME`, `ABORT`, status and file operations.
The one deliberate exception is **attended manual control**: an operator can
explicitly take over with `MANUAL`, send *bounded* `MANUAL_CONTROL` setpoints,
and release with `AUTO`. Those setpoints are clamped on both Pis, are never
retransmitted, and stop the boat if they stop arriving. The boat still executes
its own failsafe locally if the link drops.

Communication is ordinary IP over Wi-Fi today and can move to Wi-Fi HaLow
(IEEE 802.11ah) for roughly 1 km later without changing the application
protocol.

---

## 2. Bill of materials and wiring

### 2.1 Boat Pi

| Component | Specification | Connection |
|-----------|---------------|------------|
| Raspberry Pi | Pi 4 or Pi 5, 4 GB+ recommended | — |
| GNSS / DGPS | u-blox F9P-class, RTK capable; DGPS optional | UART `/dev/ttyAMA0` @ 115200. GPS VCC→Pi pin 2 (5V), RX→Pi pin 8 (TXD), TX→Pi pin 10 (RXD), GND→Pi pin 6 (GND) |
| Left thruster | T60 860 KV | ESC signal → BCM GPIO 12 (physical pin 32), white wire |
| Right thruster | T60 860 KV, opposite rotation | ESC signal → BCM GPIO 13 (physical pin 33), black wire |
| ESCs | 2× 50 A bidirectional | 1000 µs reverse / 1500 µs neutral / 2000 µs forward @ 50 Hz |
| ESC ground | Brown wires | Physical pins 30 and 34 (GND) |
| Battery monitor | INA226 | I²C bus 1, address `0x40`, shunt `0.002 Ω` |
| Compass | Optional NMEA HDT/HDG | `/dev/ttyUSB1` @ 4800 |
| Camera | Pi Camera Module 3 / HQ | CSI — **optional** |
| Radio | Wi-Fi or Wi-Fi HaLow | `wlan0` / `wlan1` |

**Critical:** both ESCs must see **neutral (1500 µs)** at power-on. Power the
Pi first, let the application initialise neutral PWM, then power the ESCs.

### 2.2 Screen Pi

| Component | Specification |
|-----------|---------------|
| Raspberry Pi | Pi 4 or Pi 5, 4 GB+ recommended |
| Display | 7–10" HDMI/DSI touchscreen, 800×480 minimum |
| Radio | Wi-Fi or Wi-Fi HaLow matching the boat |
| Buttons (optional) | `ABORT`, `HOLD`, `RETURN_HOME`, `PAUSE`, `START` on BCM GPIO |

### 2.3 Power and grounding

- Common ground for Pi, ESCs, sensors and radio.
- Regulated 5 V supply for each Pi; do not rely on the ESC BEC alone.
- Fuse the main battery feed.
- Keep the radio antenna clear of ESC and power cabling.
- Default battery thresholds assume a 6S pack: warning 21.0 V, critical 19.5 V.

---

## 3. Flash both Pis

1. Install **Raspberry Pi Imager** on your computer.
2. Flash **Raspberry Pi OS Bookworm** (desktop for the screen Pi, Lite for the
   boat Pi).
3. In the Imager advanced settings, set:
   - hostname: `boat-pi` and `screen-pi`
   - username and password
   - Wi-Fi SSID and password (the network both Pis will share)
   - enable SSH
4. Boot each Pi, then update it:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

5. Confirm the clock is sane on both Pis (logs and command timestamps depend on
   it):

```bash
timedatectl
```

---

## 4. Connect the two Pis wirelessly

Both Pis join the **same ordinary Wi-Fi network** (router or phone hotspot).
You do **not** need to know either Pi's IP address, and you do **not** need a
terminal on the Pis.

### 4.1 Join Wi-Fi from the touchscreen

On the Screen Pi, use **WI-FI SETUP** in the kiosk mission bar, or open
**USV Wi-Fi Setup** on the desktop (installed by
`scripts/install_autostart.sh`). Pick the network, enter the password if needed,
and connect. The window shows the Pi's address and mDNS name when connected.
After joining the same network as the Boat Pi, the kiosk auto-discovers the boat
(no IP entry required).

The Boat Pi normally runs headless, so set its Wi-Fi when writing the card with
Raspberry Pi Imager. If you installed a desktop on it, copy
`screen_pi/scripts/wifi_setup.py` across and run it there — it is the same
window and needs only Python's standard library plus NetworkManager.

The install scripts set fixed mDNS hostnames:

| Device | Reachable as |
|--------|--------------|
| Screen Pi | `usv-screen.local` |
| Boat Pi | `usv-boat.local` |

Avahi is enabled by the scripts, so `ping usv-boat.local` works from the screen
Pi or a laptop without looking up an address.

### 4.2 Automatic peer discovery

The shipped configs use `auto` for the peer address:

```yaml
# boat_pi/config/link.yaml
ground_host: auto

# screen_pi/config/ground_station.yaml
boat_host: "auto"
```

Each end learns the other's address from the first valid packet it receives.
The screen broadcasts its first pings until the boat answers; the boat
broadcasts its first telemetry until the screen answers. After that, both
sides use the learned address, so a DHCP lease change is harmless. No static
IP, no router reservation and no YAML edit are required.

If you prefer to pin an address, `boat_host` / `ground_host` also accept a
literal IPv4 address or a hostname such as `usv-boat.local`.

### 4.3 Verify the link

From the screen Pi (or any laptop on the same network):

```bash
ping -c 4 usv-boat.local
```

The kiosk shows **`LINK UP`** once telemetry arrives. If it stays `DOWN`, check
that both Pis are on the same SSID and that the boat service is running.

### 4.4 Ports that must match

| Purpose | Protocol | Port |
|---------|----------|------|
| Telemetry (boat → screen) | UDP | 14550 |
| Commands (screen → boat) | UDP | 14551 |
| Mission/file transfer | TCP | 14552 |
| Video | UDP | 14560 |

If a firewall is enabled on either Pi, allow these ports. On a clean Raspberry
Pi OS install no extra firewall rule is normally needed.

### 4.5 Direct Pi-to-Pi Wi-Fi

A direct Wi-Fi connection (one Pi as an access point) is possible but is **not
the default** and adds setup complexity. Use a router, a phone hotspot, or the
HaLow access-point arrangement in [section 10](#10-wi-fi-halow-for-1-km). The
application only needs IP reachability; it does not care which radio provides
it.

---

## 5. Install the software

Copy the two folders to the Pis. From your development machine:

```bash
scp -r boat_pi   pi@192.168.50.20:/home/pi/usv/
scp -r screen_pi pi@192.168.50.10:/home/pi/usv/
```

Or use the helper (it copies both):

```bash
bash boat_pi/scripts/deploy.sh \
  --boat=pi@192.168.50.20 --screen=pi@192.168.50.10
```

> After the initial copy, you can use `usv-boat.local` / `usv-screen.local`
> instead of the addresses above.

### 5.1 Boat Pi

```bash
ssh pi@192.168.50.20
cd /home/pi/usv/boat_pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_service.sh
sudo reboot
```

`setup_pi.sh` enables the hardware UART and I²C, installs the runtime packages
and adds your user to the `gpio`, `i2c`, `spi`, `video` and `dialout` groups.

`install_service.sh` sets the hostname to `usv-boat`, enables avahi, and
installs `usv-boat.service` running `start_boat.sh --remote --headless` with
`Restart=always`. **From then on the boat stack starts by itself on every
boot — no terminal and no monitor are needed.**

If you want to pin Python versions, create `boat_pi/venv`; the start script
uses it automatically when present. `pip install -r requirements.txt` is
otherwise optional because `setup_pi.sh` installs the same packages with apt.

### 5.2 Screen Pi

```bash
ssh pi@192.168.50.10
cd /home/pi/usv/screen_pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_autostart.sh
sudo reboot
```

`setup_pi.sh` installs the display, GPIO and networking packages and validates
the config. `install_autostart.sh` sets the hostname to `usv-screen`, enables
avahi and desktop auto-login, installs the XDG autostart entry that launches the
kiosk when the desktop session starts, and adds the **USV Kiosk** and
**USV Wi-Fi Setup** desktop shortcuts. Reboot after running it.

Optional: on a headless image with no desktop session, the checked-in systemd
unit is available instead of the desktop autostart:

```bash
sudo cp services/usv-screen.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now usv-screen
journalctl -u usv-screen -f
```

---

## 6. Configure the radio link

### 6.1 Boat — `boat_pi/config/link.yaml`

```yaml
link:
  enabled: true
  boat_bind_ip: 0.0.0.0          # listen on all interfaces
  ground_host: auto              # learn the screen Pi from its first packet
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560
  telemetry_rate_hz: 5.0
  heartbeat_timeout_s: 2.0
  link_loss_timeout_s: 6.0
  loss_action: safe_hold         # safe_hold | return_home | continue
  require_link_before_arm: true

  # Attended manual control limits (the console clamps to the same values)
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_ramp_rate_pct_per_s: 120.0
  manual_command_timeout_s: 1.0  # stop if setpoints stop arriving
```

`ground_host: auto` replies to whichever ground station last sent a valid
packet. A literal IPv4 address or `usv-screen.local` also works if you want to
pin it.

### 6.2 Screen — `screen_pi/config/ground_station.yaml`

```yaml
ground_station:
  boat_host: "auto"              # discover the boat from its first packet
  bind_ip: "0.0.0.0"
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560
  ping_interval_s: 1.0
  stale_telemetry_s: 2.0
  link_loss_timeout_s: 6.0
  critical_commands: "ABORT,HOLD,RETURN_HOME,PAUSE,MANUAL,AUTO"
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_send_hz: 10.0
  halow_mode: false
```

The four ports **must match** between the two files. The addresses do not need
to be written down at all: `auto` learns them at runtime. `MANUAL_CONTROL` is
deliberately absent from `critical_commands` because a stale throttle setpoint
must never be retransmitted.

### 6.3 Screen — `screen_pi/config/screen.yaml`

```yaml
screen:
  ground_config: "../config/ground_station.yaml"
  fullscreen: false              # windowed by default so taskbar/Wi-Fi are accessible
  gpio_buttons: ""               # e.g. "ABORT=27,HOLD=22,RETURN_HOME=23,PAUSE=24,START=25"
  arm_hold_ms: 1500
  arm_countdown_s: 3
```

### 6.4 Boat hardware — `boat_pi/config/hardware.yaml`

Edit with the values measured on your boat:

- left ESC output: BCM `12`
- right ESC output: BCM `13`
- pulse endpoints: `1000 / 1500 / 2000 µs` at 50 Hz
- motor invert flags (verify direction with propellers removed)
- GNSS port/baud
- INA226 shunt resistance
- compass settings, if fitted

### 6.5 Optional hardware

- **DGPS:** leave `dgps.enabled: false` if not fitted. The workflow continues on
  standard GNSS and DGPS checks report `SKIP`.
- **Camera:** leave disabled or unplugged if not fitted. It is reported as
  absent, not as a fatal failure.
- **Compass:** when disabled, heading falls back to GNSS course over ground.

---

## 7. Bench verification

Run these **with propellers removed** and the boat restrained.

### 7.1 Boat readback self-test (never commands thrust)

```bash
cd /home/pi/usv/boat_pi
source venv/bin/activate
python main.py --no-simulate --hardware-test --tolerant-hardware
```

Expected output is one PASS/SKIP/FAIL line per subsystem:

| Subsystem | PASS means |
|-----------|------------|
| GNSS | Driver healthy and a fix record can be read |
| Battery | INA226 readable, voltage > 0 |
| Compass | Healthy and heading readable (or reported as not fitted) |
| Thrusters | Health check only; no motion command is sent |
| Camera | Frame capture works (or reported unhealthy) |

`--tolerant-hardware` allows a missing non-critical sensor during bench
bring-up. Do not use it to hide a failure on a flight-critical sensor.

### 7.2 Full simulation on one computer

```bash
cd boat_pi
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml --max-steps 80000
```

A complete run prints `[PHASE 1/6]` … `[PHASE 6/6]` and ends with
`final state: COMPLETED`.

> The shipped `link.yaml` has `require_link_before_arm: true`, so a
> single-process simulation either needs the screen running at the same time or
> a temporary config with `link.enabled: false`.

### 7.3 Screen dry-run and short headless run

```bash
cd /home/pi/usv/screen_pi
source venv/bin/activate
python main.py --dry-run
python main.py --headless --duration 30
```

### 7.4 Two-process link test

Terminal 1 (boat):

```bash
cd /home/pi/usv/boat_pi
python main.py --no-simulate --remote
```

Terminal 2 (screen):

```bash
cd /home/pi/usv/screen_pi
python main.py --headless --duration 30
```

The screen should report `LINK UP` and fresh telemetry.

---

## 8. The complete operating workflow

### Phase 1 — Power on and link up

1. Place the boat in the water or on the bench, restrained.
2. Confirm the area is clear and the drive-power cut is accessible.
3. Power the boat Pi and wait for boot. `usv-boat.service` starts the stack in
   `--remote --headless` mode automatically; no terminal is needed. On startup
   the boat logs GPS port/baud, wiring, and whether a fix or NMEA stream is
   present; autonomous navigation waits for an accurate home fix before arming.
4. Power on the screen Pi. The kiosk starts automatically at desktop login
   (installed by `scripts/install_autostart.sh`) in a **windowed** view with the
   taskbar visible so the operator can access Wi-Fi/network controls.
5. **Step 0 — connect Screen Pi to Wi-Fi using the screen:** tap **WI-FI SETUP**
   in the kiosk mission bar (or open the desktop Wi-Fi Setup shortcut), join the
   same Wi-Fi network as the Boat Pi, then wait for auto-discovery. No IP entry
   or terminal is required; the screen shows **`LINK UP`** when telemetry arrives.
6. Confirm the screen shows **`LINK UP`** and moving telemetry (GNSS, battery,
   heading, link margin). The console discovers the boat automatically; if you
   need the address for a laptop, it is `usv-boat.local`.

If you must start either side by hand, the equivalent commands are:

```bash
# Boat Pi
cd /home/pi/usv/boat_pi
python3 main.py --no-simulate --remote --headless

# Screen Pi
cd /home/pi/usv/screen_pi
python3 main.py
```

### Phase 2 — Acquire home

The boat averages a stable GNSS fix to establish the home position. The screen
shows real-time GPS status (fix type, satellites, HDOP, lat/lon), home location,
and home distance once acquired. Wait for the screen to report home acquisition
complete. If the fix quality is poor or NO FIX is shown, move to open sky; do not
arm without a usable fix. The GPS wiring is verified at startup (pin 2/5V, 6/GND,
8/TXD, 10/RXD to `/dev/ttyAMA0` by default).

### Phase 3 — Telemetry and UI

The screen shows camera feed and parameters above the controls. The mission bar
includes **WI-FI SETUP**, **UPLOAD KML**, spacing dropdown, **LOAD MISSION**, and
live status (GPS, Home, WPs created, WP reached). The six mission buttons are
horizontal at the bottom, left-to-right: **START, PAUSE, RESUME, HOLD,
RETURN_HOME, ABORT**. Manual/autonomous controls are on the same screen.

Check the panels before loading a mission:

| Panel | What to check |
|-------|---------------|
| Link | `UP`, margin acceptable, no growing airtime loss |
| Boat | State, armed flag, mission state, GPS fix/sats/HDOP, home location |
| Mission | Waypoints created, waypoint reached/total, planned track on map |
| Battery | Voltage above warning; current not abnormal |
| Camera | Feed live, if fitted |
| Events | No repeated faults or rejected commands |

### Phase 4 — Upload the survey boundary

1. Select the **Spacing (m)** dropdown in the mission bar (default 12 m).
2. Tap **UPLOAD KML** and pick a boundary KML. After upload is verified, the
   screen automatically sends **LOAD MISSION** with the selected spacing so
   waypoints are created immediately.
3. You can also tap **LOAD MISSION** to re-plan an already uploaded boundary
   with the currently selected spacing.
4. The KML must be a closed WGS84 polygon, with no self-intersections, under
   2 MB, and one survey area per file.
5. The boat validates the polygon, generates the lawnmower waypoints at the
   selected spacing, and returns the plan.

### Phase 5 — Review the plan

Check:

- planned track and waypoint count on the map
- **WPs created** and **WP reached** counters (real-time)
- selected line spacing
- GPS fix and home location are valid
- no waypoint outside the intended area

If the plan is wrong, change spacing or fix the KML and upload/load again. Do not arm.

### Phase 6 — ARM and run

Pre-arm checks must all be green:

- [ ] Link `UP` and telemetry fresh
- [ ] GNSS fix quality and satellite count acceptable
- [ ] Battery above warning/critical thresholds
- [ ] Thrusters report healthy
- [ ] Mission loaded and home position acquired
- [ ] No active alarm
- [ ] Link margin / airtime budget `OK`
- [ ] Area clear of people, swimmers, lines and obstructions

Then:

1. Press and **hold START for 1.5 seconds**.
2. The screen shows a **3-second countdown**.
3. At zero the boat arms and begins the mission.

Behaviour:

- Releasing **during the 1.5 s hold** cancels the gesture.
- Releasing **after the hold completes** does **not** cancel the countdown.
- `HOLD`, `ABORT`, `RETURN_HOME`, link loss or an active alarm cancels the
  countdown.
- The countdown fires automatically at zero; there is no hidden confirmation.

### Phase 7 — Monitor

Watch the map/track, waypoint progress, battery, video (if fitted), link margin,
airtime budget and the event log. Keep the drive-power cut and operator controls
available at all times.

### Phase 8 — Intervene

| Command | Effect | Resumable? |
|---------|--------|------------|
| `PAUSE` | Zero thrust, hold position | Yes, with `RESUME` |
| `RESUME` | Continue a paused mission | — |
| `HOLD` | Unconditional stop in place | No |
| `RETURN_HOME` | Navigate to acquired home | Yes, `PAUSE` cancels |
| `ABORT` | Zero thrust, terminate mission | No |
| `MANUAL` | Take attended manual control (stops the mission first) | — |
| `MANUAL_CONTROL` | Bounded throttle/steering setpoint | Superseded by the next setpoint |
| `AUTO` | Leave manual control, return to autonomous stack | — |

Safety commands are **never** blocked by the ARM interlock. `ABORT` has the
highest priority and the most aggressive retry policy.

### Attended manual control

The manual bar sits above the six mission buttons. Press **TAKE MANUAL** to send
`MANUAL`; the boat issues `SAFE_HOLD`, waits for the mission thread to stop,
then starts its manual loop. Use the THR and STEER `◀`/`▶` buttons to change
the setpoint, and **STOP** to zero it. Press **RELEASE (AUTO)** to send `AUTO`.

> **Manual takeover ends the mission.** `SAFE_HOLD` is terminal, so `RESUME`
> cannot continue it. Pressing **START** afterwards builds a fresh executor and
> runs from waypoint 0, so the area must be re-flown from the beginning.

While manual control is active the mission executor is not running, so its
automatic battery/GNSS safety rules are not evaluated. The link watchdog and
the manual setpoint timeout still are.

Manual control is deliberately bounded:

- throttle and steering are clamped to `manual_max_*_pct` on both Pis;
- the manual controller ramps instead of stepping straight to a new value;
- setpoints are **not** retransmitted — only the newest value is on the wire;
- the console repeats the setpoint at `manual_send_hz` as a heartbeat;
- if setpoints stop for `manual_command_timeout_s` (default 1 s), the boat
  stops and reports `MANUAL CONTROL TIMED OUT`.

Any `PAUSE`, `HOLD`, `RETURN_HOME` or `ABORT` also leaves manual control.

If the link is lost, do **not** chase the boat. It executes its configured
`loss_action` (`safe_hold` by default) and waits for recovery.

### Phase 9 — Finish and collect data

1. Confirm thrusters stopped/disarmed.
2. Stop the applications or services.
3. Switch off drive power at the battery/master switch.
4. Power down the Pis cleanly (`sudo shutdown -h now`).
5. Copy the data:

```text
boat_pi/output/csv/<mission_id>/telemetry.csv
boat_pi/output/csv/<mission_id>/waypoints.csv
boat_pi/output/csv/<mission_id>/summary.csv
boat_pi/output/reports/<mission_id>.json
boat_pi/missions/planned/<mission_id>.kml
boat_pi/logs/usv.log
```

The screen records its own telemetry CSV and event log under
`screen_pi/output/` and `screen_pi/logs/`.

---

## 9. Every command in one place

### 9.1 On the boat Pi

```bash
cd /home/pi/usv/boat_pi
source venv/bin/activate

# Simulated mission (no hardware)
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml --max-steps 80000

# Simulated mission with the Tk GUI
python main.py --simulate --boundary missions/input/sample_survey.kml

# Readback-only hardware self-test (never commands thrust)
python main.py --no-simulate --hardware-test --tolerant-hardware

# Ground-station mode for a remote mission
python main.py --no-simulate --remote

# Ground-station mode with a status line every 5 s (0 = quiet)
python main.py --no-simulate --remote --link-status 5

# Local mission with real hardware and a specific boundary
python main.py --no-simulate --headless \
  --boundary missions/input/survey.kml --line-spacing 5 --max-steps 80000

# Plan preview / KML inspection without moving the boat
python scripts/load_mission.py missions/input/survey.kml --line-spacing 5

# Services (installed by scripts/install_service.sh; start automatically)
sudo systemctl start usv-boat
sudo systemctl stop usv-boat
sudo systemctl status usv-boat
journalctl -u usv-boat -f
```

Boat options:

| Option | Meaning |
|--------|---------|
| `--simulate` | Simulated hardware (default) |
| `--no-simulate` | Real hardware drivers |
| `--headless` | Text status only, no GUI |
| `--remote` | Ground-station mode; wait for screen commands |
| `--hardware-test` | Sensor readback self-test only |
| `--tolerant-hardware` | Allow missing non-critical sensors during self-test |
| `--boundary PATH` | Survey boundary KML |
| `--kml-dir PATH` | Directory of KMLs |
| `--line-spacing M` | Override survey line spacing |
| `--max-steps N` | Control-loop iteration limit |
| `--dt S` | Control-loop timestep |
| `--config PATH` | Base YAML config |
| `--out-dir PATH` | Report output directory |
| `--auto-start` | Skip interactive confirmations |
| `--link-status S` | Seconds between link status lines in `--remote` |

### 9.2 On the screen Pi

```bash
cd /home/pi/usv/screen_pi
source venv/bin/activate

# Kiosk (windowed by default; taskbar visible for Wi-Fi/setup)
python main.py

# Kiosk with physical buttons
python main.py --use-gpio

# Headless operator view for a smoke test
python main.py --headless --duration 30

# Build everything and report, but start no threads
python main.py --dry-run

# Override the boat address
python main.py --boat-ip 192.168.50.20

# Debug logging
python main.py --log-level DEBUG

# Wi-Fi onboarding without a terminal
python3 scripts/wifi_setup.py

# Reinstall the desktop autostart entry
sudo bash scripts/install_autostart.sh

# Optional systemd launcher (headless image, no desktop session)
sudo systemctl start usv-screen
sudo systemctl stop usv-screen
sudo systemctl status usv-screen
journalctl -u usv-screen -f
```

Screen options:

| Option | Meaning |
|--------|---------|
| `--screen-config PATH` | Kiosk config (default `config/screen.yaml`) |
| `--ground-config PATH` | Boat/console config; defaults to the one named by the screen config |
| `--headless` | Print the operator view instead of opening a window |
| `--use-gpio` | Read the physical buttons (off by default) |
| `--duration S` | Run for S seconds then exit |
| `--log-level LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `--dry-run` | Build and report only; no threads |
| `--boat-ip IP` | Override the boat address |

### 9.3 On the development machine

```bash
# Copy both packages to the Pis
bash boat_pi/scripts/deploy.sh \
  --boat=pi@192.168.50.20 --screen=pi@192.168.50.10

# Protocol parity (must pass before deployment)
python screen_pi/sync_protocol.py --check

# Tests
cd boat_pi && python -m pytest -q
cd ../screen_pi && python -m pytest -q

# Integration tests
cd ../boat_pi && python -m pytest tests/integration -v

# Lint and types
cd ..
ruff check boat_pi screen_pi
cd boat_pi && python -m mypy src/usv
cd ../screen_pi && python -m mypy
```

On Windows PowerShell, activate the environment with
`.\venv\Scripts\Activate.ps1` instead of `source venv/bin/activate`.

---

## 10. Wi-Fi HaLow for ~1 km

The application protocol does not change. Only the radio interface and its
timing/bandwidth settings change.

1. Fit a HaLow module (for example Morse Micro MM6108 or Newracom NRC7292) on
   each Pi.
2. Bring up the HaLow interface and confirm it exists:

```bash
iw dev
iw phy | grep -iE 'halow|802\.11ah|\bAH\b'
ip link
```

3. Put both interfaces on the same HaLow network with static addresses, for
   example `192.168.50.10` (screen) and `192.168.50.20` (boat).
4. On the boat, enable the HaLow overlay by editing
   `config/wifi_halow.yaml` and setting `wifi_halow.enabled: true` (and the
   `link.*` addresses it documents). The loader always layers that file; its
   link/video tuning is only applied when `enabled: true`. Then start normally:

```bash
cd /home/pi/usv/boat_pi
python3 main.py --no-simulate --config config/default.yaml --remote
```

Do **not** pass `--config config/wifi_halow.yaml`: that file is an overlay,
not a complete configuration.

`config/wifi_halow.yaml` already sets:

- `wifi_halow.enabled: true`
- interface `wlan1`
- SSID `USV-HALOW`
- conservative `telemetry_rate_hz: 2.0`, `link_loss_timeout_s: 10.0`
- reduced video: 3 fps, 320 px wide, quality 40

5. On the screen, set `halow_mode: true` in
   `screen_pi/config/ground_station.yaml` and match the addresses and ports.
6. Verify the link budget on the screen reports `OK` **before** arming at
   distance.
7. Run a progressive range test: same desk → same room → across a field →
   increasing distance. Do not start at maximum range.

HaLow is slower than standard Wi-Fi. Expect longer latency and lower video
quality. The boat's link watchdog allows for this through the longer timeouts in
`wifi_halow.yaml`.

---

## 11. Automated testing and static analysis

Run each suite from its own package directory.

```bash
# Boat
cd boat_pi
python -m pytest -q
python -m pytest tests/integration -v
python -m mypy src/usv

# Screen
cd ../screen_pi
python -m pytest -q
python -m mypy

# Shared lint and protocol parity (from the repository root)
cd ..
ruff check boat_pi screen_pi
python screen_pi/sync_protocol.py --check
```

Current expected results in this repository:

- `boat_pi`: **215 passed** (includes the 16 integration tests)
- `screen_pi`: **358 passed**
- `ruff`: all checks pass
- `mypy`: no issues in either package
- protocol copies: in sync

These tests prove the software logic, protocol, planning, persistence, safety
state machine, arm gate and UI rendering. They **do not** prove ESC endpoints,
thrust, GNSS accuracy, radio range, thermal behaviour or watertightness.

---

## 12. Troubleshooting

| Symptom | First checks | Fix |
|---------|--------------|-----|
| No GNSS fix | Antenna sky view, UART wiring, baud, `gpsmon /dev/ttyAMA0` | Correct wiring/baud; move antenna; wait for cold start |
| DGPS never used | `dgps.enabled`, correction port, fix quality ≥2 | Enable and wire RTCM; otherwise continue on GNSS |
| Battery reads 0 V | `i2cdetect -y 1`, address `0x40`, shunt, I²C wiring | Correct address/shunt; re-seat connector |
| Thrusters do not arm | Arm gate/link, pre-arm failures, ESC neutral at power-on | Resolve the reported blocking check; power ESCs after the Pi is at neutral |
| One motor runs backwards | Motor/prop orientation, `motor_invert_*` | Fix invert flags or swap two motor leads |
| Boat turns instead of going straight | Motor direction, differential mixing, trim | Verify both sides produce forward thrust, then retune |
| Thrusters jitter | PWM backend, ground, power spikes, signal routing | Common ground, lgpio backend, separate signal from power |
| Camera missing | CSI cable, Picamera2, `camera.enabled` | Re-seat cable; camera is optional and absent is not fatal |
| Link stays `DOWN` | `ping usv-boat.local`, same SSID, matching ports, firewall | Fix Wi-Fi/firewall; confirm the boat service is running |
| Link `DEGRADED` | RSSI, distance, interference, video bitrate, `iw dev` | Move closer, reduce video, change channel |
| Commands time out | UDP 14551 blocked, `boat_host` not learned yet, boat service not running | Wait for the first telemetry packet; check ports/firewall |
| Kiosk never starts | Desktop auto-login/autostart entry, `DISPLAY`, session login | Run `sudo bash scripts/install_autostart.sh` (it enables auto-login), then reboot; start it by hand from the **USV Kiosk** desktop icon |
| Wi-Fi cannot be joined | `nmcli` / NetworkManager, adapter, password | Open **USV Wi-Fi Setup**, or use `raspi-config` |
| Manual stops by itself | `manual_command_timeout_s`, console heartbeat, link | Keep the kiosk running; press TAKE MANUAL again after a timeout |
| KML upload fails | TCP 14552 blocked, file > 2 MB, unsafe name, SHA mismatch | Check size/name, firewall, retry |
| Video missing | Camera enabled, UDP 14560, Pillow on screen, bandwidth | Enable camera/Pillow; lower fps/quality |
| Arming blocked by link margin | Budget report / RSSI | Improve link; do not bypass the gate |
| Boat arms only when screen is running | `require_link_before_arm: true` | Expected. Start the screen, or change policy deliberately |
| Pre-arm fails `link:NEVER_SEEN` | No screen contact yet | Start screen + boat together, or disable link deliberately in a test config |
| `could not open a window` | `DISPLAY`, X/Wayland, permissions | Run in a graphical session or use `--headless` |
| Tk missing | `python3 -c "import tkinter"` | `sudo apt install python3-tk` |
| START does nothing | Link down/degraded, stale telemetry, no mission, alarm | Read the block reason on screen |
| Countdown cancels itself | HOLD/ABORT/RTH, link loss or alarm | Resolve the active alarm/link issue |
| Kiosk restarts repeatedly | UI watchdog, process crash, display hang | Check `logs/kiosk.log`; investigate the root cause |
| No telemetry CSV | `--out-dir`, disk space, mission started | Check path/permissions; verify mission reached `RUNNING` |
| SQLite locked | Two processes writing the same DB | Run one boat process per mission directory |
| Timestamps wrong | Pi clock/NTP | `timedatectl`, enable NTP |

Useful diagnostic commands:

```bash
# Boat
cd /home/pi/usv/boat_pi
tail -f logs/usv.log
ls -R output/csv output/reports missions/planned
python main.py --simulate --hardware-test
python main.py --no-simulate --hardware-test --tolerant-hardware

# Screen
cd /home/pi/usv/screen_pi
tail -f logs/kiosk.log
journalctl -u usv-screen -f        # only if the optional systemd unit is used
ls -R output logs missions/inbound
python main.py --dry-run

# Network
ping -c 4 usv-boat.local
ping -c 4 usv-screen.local
iw dev
ss -lunp | grep -E '14550|14551|14560'
```

When asking for help, include the command that failed, the full traceback or log
excerpt, `python --version`, the OS, config snippets with secrets removed, and
whether the boat was simulated or real hardware.

---

## 13. Safety rules and final verdict

### 13.1 Non-negotiable safety rules

1. **Propellers off for every bench test.** Verify direction and endpoints
   before the boat ever moves.
2. **The boat owns propulsion.** The screen sends high-level commands only.
3. **Never bypass the arm interlock or the link gate** on or near water.
4. **Test in simulation first.** `python main.py --simulate` needs no hardware.
5. **Keep the drive-power cut reachable.** If the Pi itself fails, cut power at
   the battery/master switch.
6. **Never chase a boat whose link is lost.** It executes its own
   `loss_action` and waits.
7. **Never claim water readiness from unit tests alone.** HIL and attended
   water trials are separate, mandatory milestones.

### 13.2 Final verdict

**Software: complete.**

- Two clean deployable packages, each with `main.py` as the only runtime entry
  point.
- HAL/protocol abstractions, dataclasses/type hints, exception hierarchy,
  structured JSON logging.
- Full autonomous workflow: link-up → home acquisition → telemetry/UI → KML
  upload → lawnmower plan → hold-to-arm + countdown → autonomous run → monitor
  → PAUSE/HOLD/RETURN_HOME/ABORT → return home on fault.
- Optional DGPS and camera are skipped gracefully.
- E-stop switch and echo sounder/depth pipeline removed completely.
- Both test suites, integration tests, lint, type checks and protocol parity
  pass.

**Hardware: not validated here.**

- No physical HIL, bench thrust test or water trial has been performed in this
  environment.
- Before commercial operation, complete the bench checks in
  [`docs/HARDWARE_SETUP.md`](docs/HARDWARE_SETUP.md), the safety review in
  [`docs/SAFETY.md`](docs/SAFETY.md), and an attended water trial.
