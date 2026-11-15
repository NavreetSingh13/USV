# Changelog

All user-visible changes are tracked here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.4.0] - 2026-11-10

### Removed
- The E-stop switch, its GPIO readback driver, the `ArmBlock.ESTOP` arm-gate
  block, and all associated configuration, telemetry, UI and test references.
- The echo sounder and the entire depth/bathymetry pipeline: depth models,
  database/CSV columns, telemetry fields, the screen depth track and kiosk
  depth panel. This is now a navigation-only system with no echo-sounder link.

### Changed
- `CONFIG_SCHEMA_VERSION` is now **5**; all shipped YAML configs updated.
- Safety architecture is documented as two layers: the boat-side failsafe and
  the screen operator interlock. Drive power is cut at the battery/master
  switch if the Pi itself fails.

## [0.3.0] - 2026-11-07

### Added
- Two independent deployable packages: `boat_pi/` (vehicle computer) and
  `screen_pi/` (operator console), each with its own `main.py`, config,
  scripts, services, requirements and test suite.
- Ground-station (`--remote`) mode on the boat: telemetry/video streaming and
  mission commands over Wi-Fi or WiFi HaLow, with local key fallback.
- Screen kiosk supervisor with two-step ARM interlock, link budget, host
  health, UI watchdog and process re-exec recovery.
- Regression test for UDP receive-loop resilience to transient socket errors.
- `docs/` covering hardware setup, safety, deployment, operations, testing,
  troubleshooting and range testing.

### Changed
- `main.py` is the single runtime entry point on each Pi. `usv.cli` now only
  parses arguments and runs the readback-only hardware self-test.
- Arm-gate semantics match the operating procedure: releasing during the hold
  cancels the gesture, but releasing after the hold completes does not cancel
  the countdown. HOLD/ABORT/RETURN_HOME, link loss and active alarms cancel it.
- Optional DGPS and camera are skipped gracefully instead of failing startup.
- Screen configuration consolidates physical buttons into `screen.yaml`.

### Removed
- Legacy root-level `src/`, `tests/`, `config/`, `docs/`, `scripts/`,
  `services/`, `missions/`, `output/` and root `main.py`.
- Redundant entry points and packaging helpers: `boat_pi/scripts/run_survey.py`,
  `boat_pi/scripts/make_pi_bundle.py`, the stale screen service copy, and the
  root meta-requirements file.
- Unused optional dependencies from both requirements files.

### Fixed
- Screen RX loop and boat ground-link RX loop no longer die permanently on
  Windows `WSAECONNRESET`/transient `OSError`.
- Screen mission loading supports multiple uploaded missions, local-KML upload
  fallback and automatic load completion during UI refresh.
- Kiosk windowed mode wires a real restart handler for UI-liveness recovery.
- Camera HAL contract standardised on `capture_frame()`; battery percentage is
  optional; simulated drivers implement their abstract interfaces.

### Tests
- Both pytest suites pass; `ruff`, both `mypy` configurations and protocol
  parity are clean. Hardware-in-the-loop and on-water validation are **not**
  claimed by the automated suite.

## [0.2.0] - 2026-09-06

### Added
- Single-file operator workflow in `main.py`: run `python main.py` and the
  full survey runs — printed phase-by-phase (PHASE 1/6 start-up + camera
  through PHASE 6/6 mission + logging).
- GUI mode: native "choose file" dialog for the survey-boundary KML on the
  Raspberry Pi display, with a live camera + telemetry dashboard. The dialog
  runs on the tkinter main thread; the mission runs on a background thread.
- Camera is started in PHASE 1, **before** any arming, so video is live for
  the whole mission.
- Automatic **return-to-home on breakdown**: battery-critical, thruster-fault,
  and non-GNSS watchdog timeouts steer the boat back to the stored home
  position when one is known. GNSS loss holds the boat in place; the physical
  E-stop stops everything.
- Per-mission CSV outputs under `output/csv/<mission_id>/`:
  `waypoints.csv`, `telemetry.csv` (1 Hz), and `summary.csv` (mission ID, home
  position, waypoints, battery, `auto_completed` flag).
- Thread-safe SQLite persistence (`USVDatabase`): usable from the GUI's
  background mission thread.
- Root `conftest.py` so the test suite runs from a fresh checkout without an
  editable install or `PYTHONPATH`.
- `scripts/run_survey.py`: KML-driven full-workflow test entry point (the same
  PHASE 1-6 mission core as `main.py`) for acceptance testing with or without
  real hardware.
- `TRANSFER_TO_PI.md`: exact file list to copy to the Raspberry Pi for Thonny.
- PID/navigation control-chain integration tests
  (`tests/integration/test_navigation_control.py`): bearing-error sign
  convention, east/west turn direction, and waypoint capture via
  PID -> differential thrust -> vehicle kinematics.

### Fixed
- Breaking arming bug: `app.arm()` raised `Illegal transition INIT -> ARMED`.
  `MissionExecutor.arm()` now walks the legal lifecycle
  `READY -> MISSION_LOADED -> MISSION_VALIDATED -> HOME_ACQUIRING -> ARMED`
  (idempotent when already armed); `Application.arm()` starts the executor first.
- SQLite cross-thread crash in GUI mode
  (`SQLite objects created in a thread can only be used in that same thread`).
- `summary.csv` falsely reporting `auto_completed` when a mission ended early
  on a breakdown — it is now `True` only when `COMPLETED` and every waypoint
  was reached.
- Stale documentation: removed packaging references (`pyproject.toml`,
  `pip install -e`, the `usv-run` console script, `--auto-start`) and
  superseded gap reports; consolidated verification evidence in
  `docs/VERIFICATION_REPORT.md`.

### Changed
- Project is deliberately **packaging-free**: install with
  `pip install -r requirements.txt`; no console script, no editable install.
- Real hardware drivers (`src/usv/hal/real/`) are implemented and
  fake-injected-tested; they remain unvalidated on physical hardware.
- Repository cleaned: removed the stale `examples/` simulation script
  (superseded by `main.py` / `scripts/run_survey.py`), unused `maps/`
  placeholders, and every generated artifact (mission-planned KML, CSV/JSON
  run outputs, logs, `usv.db`, Python/pytest/ruff/mypy caches).
- Folder restructure: `scripts/make_pi_bundle.py` now builds the self-contained
  **`pi/`** deployment folder (src, config, scripts, services, missions, tests,
  docs) — one folder to copy to the Raspberry Pi. `TRANSFER_TO_PI.md` and the
  systemd unit were updated to target that bundle; `pi/` is gitignored.

### Tests
- Suite grew to **166 passed, 1 skipped** (the skipped test is the
  `USV_HIL=1`-gated Raspberry Pi smoke test).
- New coverage: application arming happy path; return-home on battery-critical
  and thruster faults; GUI/the `main.py` workflow end to end; SQLite from a
  background thread.
- `ruff check`, `black --check`, and `mypy` are all green.