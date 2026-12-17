# Screen Pi — Operator Console / Ground Station

This folder is the complete operator-side application for the USV. It runs on
a Raspberry Pi with a touchscreen and is the **only** human
interface to the boat. It never controls motors; it displays state, uploads
mission boundaries and sends high-level commands over the radio link.

`main.py` is the only runtime entry point. It starts either the fullscreen
kiosk or a headless console using the same supervisor, arm gate and command
path.

For the system overview see [`../README.md`](../README.md); for deployment see
[`../docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md).

---

## Hardware

| Item | Setting |
|------|---------|
| Display | 7–10" touchscreen, 800×480 minimum |
| Input | Touchscreen and/or physical buttons on BCM GPIO |
| Radio | Wi-Fi today; Wi-Fi HaLow (802.11ah) for ~1 km later |
| Compute | Raspberry Pi 4/5, 4 GB+ recommended |
| OS | Raspberry Pi OS with X11/Wayland for the kiosk |

Optional physical buttons are configured in `config/screen.yaml`:

```yaml
screen:
  gpio_buttons: "ABORT=27,HOLD=22,RETURN_HOME=23,PAUSE=24,START=25"
  button_debounce_ms: 40
  button_pullup: true
  safety_hold_ms: 1200
  abort_immediate: true
```

`ABORT` acts immediately. `HOLD`, `RETURN_HOME`, `PAUSE`, `RESUME` and
`START` require a deliberate hold. Buttons are active-low with pull-ups, so a
broken wire reads as “not pressed”.

---

## Layout

```text
screen_pi/
├── main.py                    # Runtime entry point (kiosk / headless)
├── config/
│   ├── screen.yaml            # Display, buttons, arm hold/countdown, budget
│   └── ground_station.yaml    # Boat address, ports, ACK policy, video
├── gs/
│   ├── app.py                 # Ground-station application model
│   ├── link.py                # UDP/TCP link, command ACK/retry
│   ├── video.py               # JPEG fragment reassembly
│   ├── mapview.py             # Local-frame map and boat trail
│   ├── mission.py             # KML upload and plan transfer
│   ├── recorder.py            # Telemetry CSV recorder
│   ├── events.py              # Event log
│   ├── config.py              # GSConfig loader/validator
│   └── ui.py                  # Shared UI widgets
├── gslink/protocol.py         # Vendored boat protocol (must stay identical)
├── kiosk/
│   ├── supervisor.py          # Ties link, arm gate, health, budget together
│   ├── armgate.py             # 1.5 s hold + 3 s countdown interlock
│   ├── inputmap.py            # GPIO buttons and fake panel
│   ├── budget.py              # Link airtime budget
│   ├── health.py              # Pi health and link margin
│   ├── watchdog.py            # UI liveness and restart policy
│   ├── config.py              # ScreenConfig loader/validator
│   ├── _paths.py              # Import path setup for direct main.py runs
│   └── ui.py                  # Tkinter kiosk window
├── scripts/
│   ├── setup_pi.sh
│   └── start_screen.sh
├── services/usv-screen.service
├── sync_protocol.py           # Protocol parity check/sync
├── tests/
├── mypy.ini
├── pytest.ini
└── requirements.txt
```

---

## Install

```bash
cd /home/pi/usv/screen_pi
sudo bash scripts/setup_pi.sh
sudo bash scripts/install_autostart.sh
sudo reboot

# Optional: pin Python versions in a venv; start_screen.sh uses it if present.
python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

`--system-site-packages` keeps the apt-installed Tk/Pillow/RPi.GPIO packages
visible from inside the venv.

`setup_pi.sh` installs Tk, Pillow, YAML and `python3-rpi.gpio`, checks for
802.11ah capability, creates the runtime directories and writes a default
config without overwriting an existing `config/ground_station.yaml`.

`install_autostart.sh` sets the hostname to `usv-screen`, enables avahi, adds
the **USV Kiosk** and **USV Wi-Fi Setup** desktop shortcuts, and starts the
kiosk at every desktop login. No terminal is needed after this point.

---

## Configuration

### `config/ground_station.yaml`

This must agree with the boat's `config/link.yaml`:

```yaml
ground_station:
  boat_host: "auto"            # learn the boat from its first packet
  bind_ip: "0.0.0.0"
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560

  ping_interval_s: 1.0
  stale_telemetry_s: 2.0
  link_loss_timeout_s: 6.0

  ack_timeout_s: 0.5
  ack_retries: 3
  critical_ack_timeout_s: 0.2
  critical_ack_retries: 8
  critical_commands: "ABORT,HOLD,RETURN_HOME,PAUSE,MANUAL,AUTO"

  video_enabled: true
  video_max_fps: 8.0
  ui_refresh_ms: 200
  missions_dir: "./missions/inbound"
  record_telemetry_csv: true
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_send_hz: 10.0
  halow_mode: false
```

`MANUAL_CONTROL` is deliberately not in `critical_commands`: a stale throttle
setpoint must never be retransmitted.

Default addressing:

| Device | Reachable as |
|--------|--------------|
| Screen Pi | `usv-screen.local` |
| Boat Pi | `usv-boat.local` |

Both configs use `auto`, so no address has to be written down. Each end learns
the other's DHCP address from the first valid packet.

`screen.yaml` also names the boat config it is paired with:

```yaml
screen:
  ground_config: "../config/ground_station.yaml"
```

That path resolves relative to `screen_pi/config/`.

### `config/screen.yaml`

| Section | Controls |
|---------|----------|
| pairing | Which ground-station config is used |
| display | Fullscreen, scales, idle lock, log panel |
| buttons | GPIO mapping, debounce, required hold |
| arming | Two-step arm, hold duration, countdown |
| link budget | Expected video bitrate and link capacity |
| watchdog | UI liveness timeout and restart budget |
| health | CPU/RAM/storage thresholds |
| housekeeping | Log/video retention and storage path |

---

## Run

```bash
# Kiosk (windowed by default; set screen.fullscreen: true for dedicated fullscreen)
python main.py

# Headless console: useful over SSH and for smoke tests
python main.py --headless
python main.py --headless --duration 30

# Validate config, link budget and paths without starting threads
python main.py --dry-run

# Enable physical GPIO buttons
python main.py --use-gpio

# Override the boat address temporarily (auto-discovery is the default)
python main.py --boat-ip 192.168.50.20

# Choose alternate config files
python main.py --screen-config config/screen.yaml \
  --ground-config config/ground_station.yaml
```

| Option | Meaning |
|--------|---------|
| `--headless` | Print the operator view instead of opening a window |
| `--duration S` | Exit after S seconds (range/smoke test) |
| `--dry-run` | Build everything and report; do not start threads |
| `--use-gpio` | Read physical buttons (off by default) |
| `--boat-ip IP` | Override `boat_host` from config |
| `--screen-config PATH` | Kiosk config (default `config/screen.yaml`) |
| `--ground-config PATH` | Boat/link config; defaults to the paired file |
| `--log-level LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

---

## Operator workflow

```text
Screen Pi (operator)                   Boat Pi (vehicle)
─────────────────────                  ─────────────────
1. Boot → link comes up
2. LINK UP, telemetry and video
3. Select or upload boundary KML  ───▶ validate + plan lawnmower
4. Review planned path            ◀─── planned track
5. Hold START 1.5 s
   → 3 s countdown
   → ARM                          ───▶ pre-arm checks + arm
6. Monitor map/video/            ◀─── telemetry, events, video
   battery/link/progress
7. PAUSE / RESUME / HOLD /
   RETURN_HOME / ABORT
8. Mission completes              ◀─── COMPLETED/report
9. Download telemetry & data
```

### ARM gesture

```text
IDLE --hold 1.5 s--> ARMING --hold completes--> READY --3 s countdown--> ARMED
  ^                      |                         |
  |                      | release during hold     | HOLD / ABORT / RTH /
  +----------------------+ cancels                 | link loss / alarm cancels
                                                   |
                                                   +--> fires automatically
```

- Releasing **during the 1.5 s hold** cancels the gesture.
- Releasing **after the hold completes** does not cancel the countdown.
- The countdown can be cancelled by `HOLD`, `ABORT`, `RETURN_HOME`, link loss
  or an active alarm.
- `ABORT`, `HOLD`, `RETURN_HOME` and `PAUSE` are **never** gated by the arm
  interlock. Only `START_MISSION` is gated.

### Commands

| Command | Effect | Resumable? |
|---------|--------|------------|
| `PAUSE` | Zero thrust, hold position | Yes (`RESUME`) |
| `RESUME` | Continue a paused mission | — |
| `HOLD` | Unconditional stop-in-place | No; use RTH/ABORT |
| `RETURN_HOME` | Navigate to acquired home | Yes (`PAUSE` cancels) |
| `ABORT` | Zero thrust, terminate mission | No |

Commands use UDP with sequence numbers, ACKs and retransmission. Safety
commands use more retries and a shorter ACK timeout. Duplicate START commands
are no-ops on the boat.

---

## Link behaviour

| Condition | Screen response |
|-----------|-----------------|
| Link `UP` | Normal operation; arm gate may open |
| Link `DEGRADED` | Warning; arming blocked until healthy |
| Link `DOWN` | Red alert; all motion commands blocked except safety commands |
| Video stale | Camera panel shows stale; link telemetry still valid |
| Boat ABORTED / fault | Prominent alarm; manual acknowledgement required |

The screen's RX loop survives transient UDP errors, including Windows
`WSAECONNRESET`, so a boat that is powered off and back on does not
permanently wedge the console.

---

## Data products

Written under `screen_pi/` unless configured otherwise:

| Path | Contents |
|------|----------|
| `output/telemetry-*.csv` | Recorded boat telemetry |
| `missions/inbound/` | Uploaded/downloaded mission KMLs |
| `logs/` | Event log |

The boat owns the authoritative telemetry, summary and report files under
`boat_pi/output/`.

---

## Auto-start

```bash
sudo bash scripts/install_autostart.sh
```

This sets the hostname to `usv-screen`, enables avahi/mDNS, adds the **USV
Wi-Fi Setup** desktop shortcut, and installs an XDG autostart entry so the
kiosk opens at every desktop login. No terminal is needed afterwards.

On a headless image with no desktop session, the checked-in systemd unit is an
alternative:

```bash
sudo cp services/usv-screen.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now usv-screen
journalctl -u usv-screen -f
```

The unit runs `scripts/start_screen.sh` at the graphical target. If no display
is available, the wrapper switches to `--headless` automatically.

---

## Tests and static analysis

```bash
cd screen_pi
python -m pytest -q
python -m mypy            # config limits the check to kiosk/
ruff check .
```

Coverage includes:

- Arm-gate hold/countdown/cancel semantics and release behaviour
- Supervisor safety-command priority and link/alarm blocks
- Input map debounce, hold gestures and fake panel
- Link RX resilience (including transient socket errors)
- Link budget, host health, watchdog/restart policy
- Ground-station telemetry/recording and mission transfer
- Kiosk configuration validation and UI state

Protocol parity with the boat:

```bash
cd ..
python screen_pi/sync_protocol.py --check
```

Hardware-in-the-loop and on-water validation are **not** part of the
automated result.

---

## Safety notes

- The screen never sends raw motor commands; it sends mission verbs.
- The boat executes its own failsafe when the link is lost; do not chase it.
- Keep the boat's drive-power cut reachable at all times.
- Test ARM, PAUSE, HOLD, RETURN_HOME and ABORT with the boat restrained.
- Verify link margin and airtime budget before long-range operation.
- A degraded or down link blocks arming; safety commands remain available.
