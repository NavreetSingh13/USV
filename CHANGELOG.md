# Changelog

## [0.1.0] - Unreleased
### Added
- Core architecture: config, models, HAL (+ simulated hardware), GIS,
  control, mission planning/execution, safety state machine, structured
  logging, diagnostics.
- Application layer (`src/usv/application.py`) and entry point (`main.py`)
  tying the full stack together end to end.
- Example script (`examples/run_simulation.py`) and mission-preview
  utility (`scripts/load_mission.py`).
- Unit, integration, and simulation-level tests.
- SQLite schema (`database/schema.sql`, not yet wired into the app).
- systemd service template (`services/usv.service`, untested on hardware).

### Not yet implemented
- Real hardware drivers (`hal/rpi.py`) — currently simulation-only.
- Telemetry wire protocol, database persistence layer, Docker/CI, security
  (auth, checksums, encrypted telemetry), full UML diagram set.
