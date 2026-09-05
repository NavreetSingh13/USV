# Autonomous Bathymetry USV — Software Stack

Reference implementation for a Raspberry Pi–based autonomous bathymetry
survey vehicle (GNSS + dual-thruster differential drive + echo sounder,
no flight controller). Full architecture/safety/testing rationale lives in
[`docs/DESIGN_SPEC.md`](docs/DESIGN_SPEC.md).

> **Status: SOFTWARE-COMPLETE FOR HARDWARE VALIDATION.** The software stack
> is verified by 96 automated tests + static analysis and a deterministic
> end-to-end simulation. **No hardware, HIL, bench, or water test has been
> performed**, and no real hardware driver is shipped
> (`TODO(HARDWARE_VALIDATION)`). See
> [`docs/HARDWARE_READINESS.md`](docs/HARDWARE_READINESS.md) and
> [`docs/FINAL_ENGINEERING_VERIFICATION_REPORT.md`](docs/FINAL_ENGINEERING_VERIFICATION_REPORT.md).

## Project structure

```
USV/
├── main.py                 # Application entry point — start here
├── pyproject.toml          # Packaging (pip install -e .)
├── requirements.txt
├── config/
│   └── default.yaml         # All subsystem configuration
├── missions/
│   ├── input/                # Boundary KML files you provide
│   ├── planned/               # Generated planned-route KML (gitignored)
│   └── completed/
├── output/
│   └── reports/               # Per-mission JSON reports (gitignored)
├── logs/                     # Rotating structured JSON logs (gitignored)
├── database/
│   └── schema.sql            # SQLite schema (not yet wired in — see below)
├── services/
│   └── usv.service            # systemd unit template
├── examples/
│   └── run_simulation.py      # Minimal scripted example
├── scripts/
│   └── load_mission.py        # Preview a planned mission without running it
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
│   ├── FINAL_IMPLEMENTATION_GAP_REPORT.md
│   └── FINAL_ENGINEERING_VERIFICATION_REPORT.md
├── src/usv/                  # The package: config, models, hal, gis,
│                              # control, mission, safety, logging,
│                              # diagnostics, application.py
└── tests/
    ├── unit/                  # Pure-logic tests (PID, GIS, watchdog, ...)
    ├── integration/            # MissionExecutor vs SimulatedHardware
    ├── simulation/             # Full Application-layer end-to-end run
    └── hil/                    # HIL harness (EMPTY — not yet implemented)
```

**What's real vs. templated:** everything under `src/usv/`, `main.py`,
`examples/`, `scripts/`, and `tests/` is working, tested code. The real
hardware drivers, `database/schema.sql`, `services/usv.service`, and
`tests/hil/` are targets for the hardware-validation phase — **not yet wired
in or tested** (see `docs/HARDWARE_READINESS.md`).

## Running the project

### Step 1 — Clone and enter the project
```bash
cd USV
```

### Step 2 — Create a virtual environment
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
```

### Step 3 — Install
Editable install (recommended — gives you `import usv` and the `usv-run` command anywhere):
```bash
pip install -e ".[dev]"
```
Or, without packaging:
```bash
pip install -r requirements.txt
export PYTHONPATH=src            # Windows: set PYTHONPATH=src
```

### Step 4 — Verify install
```bash
python -c "import usv; print('usv package OK')"
```

### Step 5 — Run the tests
```bash
pytest tests/ -q          # full suite (96 passing)
python -m ruff check .
python -m black --check .
python -m mypy src/usv --ignore-missing-imports
```

### Step 6 — Check configuration
Open `config/default.yaml` and confirm the GNSS port, thruster PWM channels,
logging directory, and control gains match your intended setup (defaults
are fine for simulation). Config is schema-gated: an out-of-date config fails
loudly against `CONFIG_SCHEMA_VERSION`.

### Step 7 — Run a simulated mission via the entry point
```bash
python main.py --simulate --auto-start --headless --boundary missions/input/sample_survey.kml --line-spacing 50 --max-steps 40000
```
This loads the config, initializes simulated hardware, validates/plans a
survey mission from the boundary KML, runs the full control loop (10 Hz),
writes logs to `logs/`, a JSON report to `output/reports/`, and stores
mission/waypoint/depth/report records in SQLite (`database/usv.db`).

*Note: the simulation is deterministic — same config + seed ⇒ identical
statistics. `--max-steps` bounds how many 0.1s ticks run. The simulated
vehicle cruises ~2 m/s; if a run ends in `RUNNING` rather than `COMPLETED`,
raise `--max-steps` or widen `--line-spacing`.*

### Step 8 — Or run the scripted example directly
```bash
python examples/run_simulation.py
```

### Step 9 — Preview a mission without running it
```bash
python scripts/load_mission.py missions/input/sample_survey.kml --line-spacing 10
```
Writes the planned route to `missions/planned/<mission_id>.kml` so you can
inspect it (e.g. in Google Earth) before executing.

### Step 10 — Run the honest HAL self-test (simulation)
```bash
python main.py --simulate --hardware-test
```
Prints one PASS/FAIL line per subsystem and exits 0 if all simulated HAL
checks pass. This is NOT a physical bench result — see `docs/HARDWARE_READINESS.md`.

### Step 11 — Check outputs
- `logs/usv.log` — structured JSON log lines, one per event
- `output/reports/<mission_id>.json` — final report with explicit
  planned/actual metrics (see §7 of `docs/USER_GUIDE.md`)
- `missions/planned/<mission_id>.kml` — the generated survey route
- `database/usv.db` — persistent mission records

## Running on real hardware

This reference implementation is **simulation-only** — `--simulate` is the
only supported mode today, because there is **no real driver for any device**
(`hal/*.py` contains only interfaces + simulated hardware). To bring up real
hardware, follow `docs/HARDWARE_SETUP.md`, which is an honest, parameter-free
target — not a record of completed wiring:

1. `sudo raspi-config` → enable UART + I2C → reboot.
2. Verify serial/I2C devices with a terminal/`i2cdetect` **before** configuring
   them (never assume a baud/address/pulse spec).
3. Bench-validate the ESC control scheme and neutral/endpoints.
4. Identify and implement real drivers satisfying the `hal.interfaces`
   Protocols (`GNSSInterface`, `ThrusterInterface`, `EchoSounderInterface`,
   `BatteryMonitorInterface`, `CompassInterface`, `EStopInterface`).
5. Wire them into `Application._init_hardware` behind `simulate=False`.
6. Exercise the HIL harness (`tests/hil/`, currently empty) before bench/
   water testing.

**Every unknown physical parameter is recorded (never invented) in
`docs/HARDWARE_ASSUMPTIONS.md` and marked `TODO(HARDWARE_VALIDATION)` in
code. No test or documentation claims HIL/bench/water validation.**

## Troubleshooting

See `docs/TROUBLESHOOTING.md` for the full table. The common sim issues:

| Symptom | Likely cause |
|---|---|
| `ModuleNotFoundError: usv` | `PYTHONPATH` not set / package not installed — see Step 3 |
| Mission ends in `RUNNING`, not `COMPLETED` | `--max-steps` too low for the survey area/spacing |
| `GISError: No polygon coordinates found` | KML has no `<Polygon><outerBoundaryIs>` — check the boundary file |
| `MissionValidationError` on load | Boundary has <3 vertices, is degenerate, or erodes to empty under `boundary_margin_m` |
| `actual_track_length_m` ≫ `planned_track_length_m` | Expected — raw GNSS noise inflates the raw track; metrics are deliberately separate |

## Contributing / project metadata
See `CONTRIBUTING.md`, `CHANGELOG.md`, `SECURITY.md`, `LICENSE`.
