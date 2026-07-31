# Autonomous Bathymetry USV — Software Stack

Reference implementation for a Raspberry Pi–based autonomous bathymetry
survey vehicle (GNSS + dual-thruster differential drive + echo sounder,
no flight controller). Full architecture/safety/testing rationale lives in
[`docs/DESIGN_SPEC.md`](docs/DESIGN_SPEC.md).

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
│   └── DESIGN_SPEC.md
├── src/usv/                  # The package: config, models, hal, gis,
│                              # control, mission, safety, logging,
│                              # diagnostics, application.py
└── tests/
    ├── unit/                  # Pure-logic tests (PID, GIS, watchdog, ...)
    ├── integration/            # MissionExecutor vs SimulatedHardware
    └── simulation/             # Full Application-layer end-to-end run
```

**What's real vs. templated:** everything under `src/usv/`, `main.py`,
`examples/`, `scripts/`, and `tests/` is working code that has been run.
`database/schema.sql` and `services/usv.service` are included as the
target for future work (persistence layer, hardware deployment) but are
**not yet wired into or tested against** the running application —
see the Changelog for the full "not yet implemented" list.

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
pytest tests/unit tests/integration tests/simulation -v
```

### Step 6 — Check configuration
Open `config/default.yaml` and confirm the GNSS port, thruster PWM channels,
logging directory, and control gains match your intended setup (defaults
are fine for simulation).

### Step 7 — Run a simulated mission via the entry point
```bash
python main.py --boundary missions/input/sample_survey.kml
```
This loads the config, initializes simulated hardware, validates/plans a
survey mission from the boundary KML, runs the full control loop, writes
logs to `logs/`, and writes a JSON report to `output/reports/`.

*Note: `--max-steps` (default 60000) bounds how many 0.1s control-loop
ticks run — enough for the bundled `sample_survey.kml` at its default 5 m
line spacing to reach `COMPLETED` (simulated vehicle speed is ~2 m/s). A
wider `--line-spacing` (e.g. 15) needs fewer waypoints and completes with
a smaller `--max-steps` (~20000). If a run ends in state `RUNNING` rather
than `COMPLETED`, raise `--max-steps` or widen the line spacing.*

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

### Step 10 — Check outputs
- `logs/usv.log` — structured JSON log lines, one per event
- `output/reports/<mission_id>.json` — final mission report (track length,
  depth samples, average depth, faults, final state)
- `missions/planned/<mission_id>.kml` — the generated survey route

## Running on real hardware

This reference implementation is **simulation-only** — `main.py --simulate`
is the only supported mode today, because there is no `hal/rpi.py` yet.
To bring up real hardware:

1. Enable UART and I2C: `sudo raspi-config` → Interface Options → UART / I2C → Enable → reboot.
2. Verify: `ls /dev/tty*` should show `ttyAMA0`; `i2cdetect -y 1` should show the battery monitor address.
3. Wire per `docs/DESIGN_SPEC.md` §3 (GNSS→UART, ESCs→PWM/I2C, echo sounder→UART/I2C, battery→I2C, e-stop→GPIO).
4. Implement `hal/rpi.py` classes satisfying the `hal.interfaces` Protocols (`GNSSInterface`, `ThrusterInterface`, `EchoSounderInterface`, `BatteryMonitorInterface`, `EStopInterface`).
5. Wire them into `Application._init_hardware` behind `simulate=False`.
6. Optionally install as a service: `services/usv.service` is a starting template (untested against real hardware).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `ModuleNotFoundError: usv` | `PYTHONPATH` not set / package not installed — see Step 3 |
| Mission ends in `RUNNING`, not `COMPLETED` | `--max-steps` too low for the survey area/spacing |
| `GISError: No polygon coordinates found` | KML has no `<Polygon><outerBoundaryIs>` — check the boundary file |
| `MissionValidationError` on load | Boundary has <3 vertices or is degenerate after repair |

## Contributing / project metadata
See `CONTRIBUTING.md`, `CHANGELOG.md`, `SECURITY.md`, `LICENSE`.
