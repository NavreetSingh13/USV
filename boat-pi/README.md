# Boat Pi — Vehicle Computer

This folder is the complete boat-side application for the USV. It runs on the
Raspberry Pi mounted on the boat and owns **all** propulsion,
navigation, sensor handling, mission execution and failsafes.

`main.py` is the only runtime entry point. The shared argument parser and the
readback-only hardware self-test live in `src/usv/cli.py`; they do not launch a
second workflow.

For the system-level overview, see [`../README.md`](../README.md); for wiring
and deployment see [`../docs/HARDWARE_SETUP.md`](../docs/HARDWARE_SETUP.md) and
[`../docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md).

---

## Hardware

| Item | Setting |
|------|---------|
| Left thruster / ESC | BCM GPIO 12 (physical pin 32), white signal wire |
| Right thruster / ESC | BCM GPIO 13 (physical pin 33), black signal wire |
| ESC ground | Physical pins 30 and 34, brown wires |
| ESC protocol | 50 Hz, 1000 µs reverse / 1500 µs neutral / 2000 µs forward |
| Thrusters | 2× T60 860 KV, CW/CCW pair |
| GNSS / DGPS | u-blox F9P-class, UART `/dev/ttyAMA0` @ 115200; DGPS optional |
| Battery monitor | INA226, I²C bus 1, address `0x40`, shunt `0.002 Ω` |
| Compass | Optional NMEA HDT/HDG, `/dev/ttyUSB1` @ 4800 |
| Camera | Pi Camera Module 3/HQ, optional |
| Radio | Wi-Fi today; Wi-Fi HaLow (802.11ah) for ~1 km later |

The software skips optional hardware gracefully:

- **DGPS disabled or absent** → standard GNSS is used; DGPS checks report skip.
- **Camera absent or unhealthy** → mission runs without video/recording.
- **Compass disabled** → heading falls back to GNSS course over ground.

---

## Layout

```text
boat_pi/
├── main.py                    # Runtime entry point (6-phase workflow / --remote)
├── config/
│   ├── default.yaml           # Base configuration
│   ├── hardware.yaml          # Bench-verified hardware values (edit on the Pi)
│   ├── hardware.yaml.template
│   ├── link.yaml              # Ground link, ports, loss action, arm gate
│   ├── wifi_halow.yaml        # Optional 802.11ah overlay
│   ├── dgps.yaml              # Optional DGPS/RTK
│   ├── navigation.yaml        # PID gains, mission geometry, speed
│   ├── mission.yaml
│   ├── battery.yaml
│   ├── camera.yaml
│   ├── safety.yaml
│   ├── logging.yaml
│   └── telemetry.yaml
├── src/usv/
│   ├── application.py         # Lifecycle and phase orchestration
│   ├── cli.py                 # parse_args + hardware self-test
│   ├── camera/                # Camera manager
│   ├── config/                # Schema, loading, YAML layering
│   ├── control/               # PID, thrust mixer, state estimator
│   ├── diagnostics/           # Health monitor, diagnostics snapshot
│   ├── gis/                   # KML I/O, coordinate transforms, validation
│   ├── hal/
│   │   ├── interfaces.py      # Runtime-checkable HAL protocols
│   │   ├── simulated.py       # Deterministic simulated devices
│   │   └── real/              # lgpio ESC, NMEA GNSS/compass, INA226,
│   │                          # PiCamera2, DGPS, HaLow
│   ├── link/                  # Ground link + canonical wire protocol
│   ├── logging/               # Structured JSON logging
│   ├── mission/               # Lawnmower planner + executor
│   ├── models/                # Dataclasses/enums (VehicleState, records, …)
│   ├── navigation/            # Geometry and home acquisition
│   ├── persistence/           # CSV, SQLite, mission report
│   ├── safety/                # Failsafe FSM, watchdogs, link watchdog
│   ├── telemetry/             # Optional local telemetry sender
│   └── ui/                    # Tk GUI, terminal, headless renderer
├── missions/
│   ├── input/                 # Survey boundary KMLs
│   ├── inbound/               # KMLs uploaded by the operator
│   ├── planned/               # Generated plans
│   └── completed/
├── output/                    # csv/, reports/, video/
├── logs/
├── scripts/
│   ├── setup_pi.sh            # One-time OS/UART/I²C dependency setup
│   ├── start_boat.sh          # systemd wrapper around main.py
│   ├── run_mission.sh         # Convenience mission launcher
│   ├── load_mission.py        # Plan preview / KML inspection
│   └── deploy.sh              # Copy both packages over SSH
├── services/usv-boat.service
├── tests/
│   ├── unit/
│   └── integration/
├── conftest.py
├── pytest.ini
└── requirements.txt
```

---

## Install

```bash
cd /home/pi/usv/boat_pi
sudo bash scripts/setup_pi.sh     # enables UART/I²C, installs apt packages
sudo reboot

python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

The venv is created with `--system-site-packages` so the apt-installed
hardware libraries (`picamera2`, `lgpio`) remain importable. `smbus2` normally
comes from apt (`python3-smbus2`); the pip install supplies it otherwise.

`setup_pi.sh` installs the runtime libraries through `apt` to avoid
PEP 668/venv conflicts on Raspberry Pi OS, and adds the user to
`gpio`, `i2c`, `spi`, `video` and `dialout`.

---

## Run

```bash
# Interactive GUI: pick a KML, run the full 6-phase workflow
python main.py

# Headless with an explicit boundary
python main.py --headless --boundary missions/input/sample_survey.kml

# Simulation (default) — no hardware required
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml --max-steps 80000

# Real hardware
python main.py --no-simulate --boundary missions/input/survey.kml

# Ground-station mode: stream telemetry/video and wait for screen commands
python main.py --no-simulate --remote

# Readback-only hardware self-test (never commands thrust)
python main.py --no-simulate --hardware-test --tolerant-hardware
```

Useful options:

| Option | Meaning |
|--------|---------|
| `--simulate` | Simulated HAL (default) |
| `--no-simulate` | Real Raspberry Pi drivers |
| `--headless` | No GUI; boundary from `--boundary` or console menu |
| `--boundary PATH` | Survey boundary KML |
| `--line-spacing M` | Override mission line spacing |
| `--max-steps N` | Control-loop iteration cap (default 60000; a full sample mission needs ~80000) |
| `--dt S` | Control-loop timestep (default 0.1 s) |
| `--config PATH` | Base config (default `config/default.yaml`) |
| `--kml-dir DIR` | KML search directory (default `missions/input`) |
| `--out-dir DIR` | Report/CSV output directory (default `output`) |
| `--remote` | Ground-station mode; requires `link.enabled: true` |
| `--link-status S` | Seconds between link status lines in `--remote` |
| `--hardware-test` | Run the readback self-test and exit |
| `--tolerant-hardware` | Allow missing non-critical sensors during bench bring-up |

### Six-phase local workflow

```text
PHASE 1/6  STARTUP + CAMERA
  config, startup self-test, camera starts before anything is armed.
PHASE 2/6  BOUNDARY KML
  GUI file dialog, console menu, or --boundary.
PHASE 3/6  HOME
  average the live GNSS/DGPS fix into a validated home position.
PHASE 4/6  PLAN
  generate the lawnmower track; write planned KML and waypoints.csv.
PHASE 5/6  CHECKS + ARM
  GNSS health, battery, thrusters, mission and home, plus the link gate.
PHASE 6/6  MISSION + LOGGING
  navigate waypoints, log telemetry.csv, write summary.csv + JSON report.
```

---

## Configuration highlights

### `config/link.yaml`

```yaml
link:
  enabled: true
  ground_host: auto               # learn the screen Pi from its first packet
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560
  telemetry_rate_hz: 5.0
  heartbeat_timeout_s: 2.0
  link_loss_timeout_s: 6.0
  loss_action: safe_hold          # safe_hold | return_home | continue
  require_link_before_arm: true
  inbound_dir: ./missions/inbound

  # Attended manual control (the console clamps to the same values)
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_ramp_rate_pct_per_s: 120.0
  manual_command_timeout_s: 1.0
```

`ground_host: auto` replies to whichever ground station last sent a valid
packet; a literal IPv4 address or `usv-screen.local` also works.

### `config/hardware.yaml`

Edit only after bench measurement:

```yaml
thrusters:
  left_esc_output: 12
  right_esc_output: 13
  pwm_frequency_hz: 50
  min_pulse_us: 1000
  neutral_pulse_us: 1500
  max_pulse_us: 2000
  motor_invert_left: false
  motor_invert_right: false
  pwm_backend: lgpio

battery:
  i2c_bus: 1
  i2c_address: 0x40
  shunt_resistance_ohm: 0.002
```

### Optional DGPS

`config/dgps.yaml` ships disabled. To use RTCM-corrected positioning:

```yaml
dgps:
  enabled: true
  port: "/dev/ttyAMA1"
  baud: 115200
  min_fix_quality: 2
```

The workflow continues on standard GNSS when DGPS is absent or not configured.

### Optional Wi-Fi HaLow

`config/wifi_halow.yaml` is layered over the matching `link`, `video` and
`wifi_halow` sections when enabled. Keep the same ports on both Pis; change
only the interface/addresses and reduce video load. See
[`../docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md).

---

## Safety and fault behaviour

The boat-side executor owns a `VehicleState` state machine:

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

- **GNSS stale/missing** → failsafe stop; the boat does not steer without a fix.
- **Battery critical** → `RETURN_HOME` when a valid home exists, else safe hold.
- **Thruster fault** → `RETURN_HOME` when navigation is possible.
- **Link loss** → `loss_action` (`safe_hold` by default).
- The boat refuses to arm if `require_link_before_arm: true` and the ground
  station has never been seen.
- On any exit path, `main.py` stops and disables the thrusters before shutdown.

Full details: [`../docs/SAFETY.md`](../docs/SAFETY.md).

---

## Tests and static analysis

```bash
cd boat_pi
python -m pytest -q
python -m mypy src/usv
ruff check .
```

Coverage includes:

- HAL contract and driver tests (including simulated optional hardware)
- KML validation, lawnmower planning, home acquisition
- PID/thrust mixing and navigation geometry
- Failsafe state transitions, watchdogs, battery/GNSS rules
- Telemetry, CSV/SQLite persistence, report statistics
- Six-phase application workflow and full simulated mission integration

Hardware-in-the-loop markers exist, but a physical boat/water trial is **not**
part of the automated result.

---

## Systemd

```bash
sudo cp services/usv-boat.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now usv-boat
journalctl -u usv-boat -f
```

The unit runs `scripts/start_boat.sh`, which detects a non-Pi host and falls
back to simulation.

---

## Safety notes

- Test with `--simulate` before every change to mission logic.
- Keep propellers removed during all bench and direction tests.
- Keep the drive-power cut reachable and test it under load.
- Verify ESC calibration and motor direction before the first water trial.
- Never operate near people or swimmers.
- Monitor battery voltage and link health continuously.
- Hardware HIL and on-water validation are required before commercial use.
