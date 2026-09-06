# Autonomous Bathymetry USV — Software Stack

Reference implementation for a Raspberry Pi–based autonomous bathymetry
survey vehicle (GNSS + dual-thruster differential drive + echo sounder,
no flight controller). Full architecture/safety/testing rationale lives in
[`docs/DESIGN_SPEC.md`](docs/DESIGN_SPEC.md).

> **Status: CODE-READY FOR HARDWARE VALIDATION.** The software stack is
> verified by 166 automated tests + static analysis and an end-to-end
> simulation, and ships **real Raspberry Pi drivers** for every HAL device
> (`src/usv/hal/real/`), unit- and integration-tested via injected fakes.
> **No physical bench, HIL, or water test has been performed** — every
> physical parameter (baud rates, I2C address, pulse endpoints, wiring)
> still needs on-boat verification. See [`docs/HARDWARE_READINESS.md`](docs/HARDWARE_READINESS.md)
> and [`docs/VERIFICATION_REPORT.md`](docs/VERIFICATION_REPORT.md).

## Project structure

```
USV/
├── main.py                 # The one file to run — start here
├── conftest.py             # pytest bootstrap (adds src/ to sys.path)
├── pytest.ini              # pytest config (registers the hil marker)
├── requirements.txt        # Runtime + dev dependencies
├── TRANSFER_TO_PI.md       # How to deploy to the Raspberry Pi (Thonny)
├── pi/                     # GENERATED deployment bundle for the Pi (gitignored)
├── config/                 # All configuration (default.yaml, hardware.yaml)
├── database/               # SQLite schema (+ runtime-built DB)
├── missions/
│   ├── input/                # Boundary KML files you provide
│   ├── planned/               # Generated planned-route KML (gitignored)
│   └── completed/
├── output/                 # Per-mission CSV + JSON reports (gitignored)
├── logs/                   # Rotating structured JSON logs (gitignored)
├── services/
│   └── usv.service            # systemd unit template
├── scripts/
│   ├── make_pi_bundle.py      # Builds the self-contained pi/ deploy folder
│   ├── run_survey.py          # KML-driven full-workflow test entry point
│   ├── load_mission.py        # Preview a planned mission without running it
│   └── setup_pi.sh            # One-shot Raspberry Pi bring-up
├── docs/
│   ├── DESIGN_SPEC.md
│   ├── USER_GUIDE.md          # How to install/plan/run (simulation)
│   ├── TESTING.md             # Test layers, determinism, fault injection
│   ├── HARDWARE_SETUP.md      # Target wiring/integration (NOT executed)
│   ├── HARDWARE_READINESS.md  # Honest readiness levels
│   ├── HARDWARE_ASSUMPTIONS.md# Every unverified physical assumption
│   ├── SAFETY.md / NAVIGATION.md / MISSION_PLANNING.md / TROUBLESHOOTING.md
│   ├── DEPLOYMENT.md
│   ├── REQUIREMENTS_TRACEABILITY.md
│   └── VERIFICATION_REPORT.md # Measured verification evidence
├── src/usv/                  # The package: config, models, hal, gis,
│                              # control, mission, safety, logging,
│                              # diagnostics, application.py
└── tests/
    ├── unit/                  # Pure-logic + real-driver (fake-injected) tests
    ├── integration/            # MissionExecutor vs SimulatedHardware
    ├── simulation/             # Full Application-layer end-to-end run
    └── hil/                    # HIL smoke test (Raspberry Pi only, gated by USV_HIL=1)
```

**What's real vs. to-be-validated:** everything under `src/usv/`, `main.py`,
`scripts/`, and `tests/` is working, tested code. The real
hardware drivers live in `src/usv/hal/real/` and are fully implemented
(NMEA GNSS/echo/compass over pyserial, INA226 battery over smbus2, servo-PWM
thrusters + E-stop over pigpio, libcamera camera) — they are unit-tested with
injected fakes but have **not** been exercised on physical hardware. All
physical parameters (device paths, baud rates, I2C address/shunt, pulse
endpoints, polarity, PID gains) remain `TODO(HARDWARE_VALIDATION)` and MUST be
bench-checked per `docs/HARDWARE_SETUP.md`. `services/usv.service` is a
systemd template; `tests/hil/` is a gated on-boat smoke test.

## Quick start (simulation, any machine)

```bash
git clone <repo> USV && cd USV
python -m venv .venv
# Windows: .venv\Scripts\activate     Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

The project ships without packaging metadata on purpose. `main.py` and
`conftest.py` put `src/` on `sys.path` for you, so you do **not** need
`PYTHONPATH` or an editable install:

```bash
python -c "import usv; print(usv.__version__)"
python -m pytest tests/ -q        # full suite (166 passing, 1 HIL skipped)
python main.py --help
```

Static analysis (also run in CI-minded workflows):

```bash
python -m ruff check .
python -m black --check .
python -m mypy src
```

## Running a mission — `main.py` is the one file you run

```bash
python main.py                                          # GUI: file dialog + live camera/telemetry
python main.py --boundary missions/input/sample_survey.kml --line-spacing 50
python main.py --headless --boundary missions/input/sample_survey.kml --line-spacing 50 --max-steps 60000
```

For a scriptable, non-interactive **acceptance test of the full workflow from
a KML file** (sim or real hardware), use `scripts/run_survey.py`, which drives
the exact same PHASE 1–6 mission core:

```bash
python scripts/run_survey.py missions/input/sample_survey.kml   # simulated
python scripts/run_survey.py missions/input/survey.kml --no-simulate   # REAL hardware on the Pi
```

See `TRANSFER_TO_PI.md` for the exact file list to copy to the Raspberry Pi for
use in Thonny.

Every phase is printed to the console for reference:

| Phase | What happens |
|---|---|
| **1/6 Startup + camera** | Load config, hardware self-test, pre-launch checks. The camera is started **before** any arming so live video/capture exists for the whole mission. |
| **2/6 Boundary KML** | The survey boundary is chosen with a native **"choose file" dialog** on the boat's display (or via `--boundary`; in `--headless` mode a numbered console menu). |
| **3/6 Plan** | A lawnmower ("boustrophedon") waypoint grid is generated from the KML and exported to `output/csv/<mission_id>/waypoints.csv` (planned route also written to `missions/planned/<mission_id>.kml`). |
| **4/6 Home** | The GNSS/DGPS receiver is turned on and the live fix is averaged (`>=50` samples, std-dev/HDOP gated) into a validated home position. |
| **5/6 Checks + arm** | Pre-arm checks (GNSS health, battery voltage, thrusters, mission loaded, home set). On **any** failure the motors are NOT armed. On success the motors are armed. |
| **6/6 Mission + logging** | The boat runs the waypoint plan using the exact GNSS/DGPS fix. `telemetry.csv` is logged at 1 Hz, and on completion/abort `summary.csv` (mission ID, home pos, waypoints, battery, auto-completion flag) and a JSON report are written. |

### Fail-safe behaviour (Phase 6)

- **Automatic return home on breakdown** — battery critical, thruster failure,
  or a non-GNSS sensor timeout sends the boat back to the stored home
  position (`RETURNING_HOME`), then holds safely.
- **GNSS loss** holds the boat in place (`FAILSAFE`) — it cannot steer home
  without a fix.
- **Physical E-stop** stops everything immediately (`SAFE_HOLD`).
- `summary.csv` `auto_completed` is `True` only when the survey finished
  (`COMPLETED` and all waypoints reached); an early return-home is flagged
  `False`, never disguised as success.

### Outputs

- `output/csv/<mission_id>/waypoints.csv` — planned survey route
- `output/csv/<mission_id>/telemetry.csv` — 1 Hz state/depth snapshot log
- `output/csv/<mission_id>/summary.csv` — mission summary (ID, home, waypoints…)
- `output/reports/<mission_id>.json` — final report (planned vs actual metrics)
- `missions/planned/<mission_id>.kml` — the generated survey route
- `logs/usv.log` — structured JSON log (size-rotated)
- `database/usv.db` — persistent mission/waypoint/depth/report records

### Useful flags

| Flag | Meaning |
|---|---|
| `--boundary <kml>` | Boundary file (skips the dialog/menu) |
| `--simulate` / `--no-simulate` | Simulated HAL (default) / real Raspberry Pi drivers |
| `--headless` | No GUI (text status + numbered KML menu) |
| `--line-spacing <m>` | Override survey line spacing |
| `--max-steps <n>` | Cap control-loop iterations (default 60000) |
| `--dt <s>` | Control-loop timestep (default 0.1) |
| `--kml-dir <dir>` | Directory for the KML dialog/menu (default `missions/input`) |
| `--out-dir <dir>` | Output root for CSV/JSON (default `output`) |
| `--hardware-test` | Per-subsystem PASS/FAIL readback table instead of a mission |
| `--config <yaml>` | Base config file (default `config/default.yaml`) |

> Simulation note: the sim is deterministic (same config ⇒ identical
> statistics). The simulated boat cruises ~2 m/s; if a run ends in `RUNNING`
> rather than `COMPLETED`, raise `--max-steps` or widen `--line-spacing`.

## Running on real hardware (Raspberry Pi)

The stack ships complete real drivers in `src/usv/hal/real/` and a real-mode
startup path (`--no-simulate`). Physical bring-up still requires on-boat
verification of every parameter — nothing here substitutes for bench/HIL/water
tests (`docs/HARDWARE_READINESS.md`).

1. Transfer the folder to the Pi, then run the one-shot bring-up script:
   ```bash
   sudo bash scripts/setup_pi.sh    # UART + I2C, apt deps, pigpiod, groups
   sudo reboot
   ```
2. Verify devices before trusting config:
   ```bash
   ls -l /dev/ttyAMA0               # GNSS UART
   i2cdetect -y 1                   # expect the battery-monitor address (default 0x40)
   ```
3. Readback-only self-test (never a commanded thrust):
   ```bash
   python3 main.py --no-simulate --hardware-test
   ```
   Exit non-zero if any subsystem is unhealthy; investigate before proceeding.
4. Bench-validate the ESC control scheme, neutral/endpoints, and motor
   directions (props OFF) as mandated by `docs/HARDWARE_SETUP.md`.
5. Run a real mission (use the on-screen KML dialog, or pass `--boundary`):
   ```bash
   python3 main.py --no-simulate --boundary missions/input/survey.kml --line-spacing 5
   ```

Every unknown physical parameter is recorded (never invented) in
`docs/HARDWARE_ASSUMPTIONS.md` and marked `TODO(HARDWARE_VALIDATION)` in code.
No test or documentation claims HIL/bench/water validation — that is the
remaining on-boat work.

## Troubleshooting

See `docs/TROUBLESHOOTING.md` for the full table. Common sim issues:

| Symptom | Likely cause |
|---|---|
| `ModuleNotFoundError: usv` | `PYTHONPATH` missing / package not installed — run from the repo root or `set PYTHONPATH=src` (see Quick start) |
| Mission ends in `RUNNING`, not `COMPLETED` | `--max-steps` too low for the survey area/spacing |
| `GISError: No polygon coordinates found` | KML has no `<Polygon><outerBoundaryIs>` — check the boundary file |
| `MissionValidationError` on load | Boundary has <3 vertices, is degenerate, or erodes to empty under `boundary_margin_m` |
| `actual_track_length_m` ≫ `planned_track_length_m` | Expected — raw GNSS noise inflates the raw track; metrics are deliberately separate |

## Project metadata

See `CHANGELOG.md` for history and `docs/REQUIREMENTS_TRACEABILITY.md` for
requirement→module→test mapping.