# Engineering Verification Report

Date of verification: **2026-09-06**. Environment: Windows 10/11, Python
3.14.6, repository root `C:\Users\DELL\VS_CODE\usv`.

## 1. Executive summary

The autonomous-bathymetry **software stack** is code-complete and verifiably
consistent: every software-completable requirement is implemented, exercised
through a deterministic end-to-end simulation, and covered by automated tests
and static analysis. **No hardware-dependent claim is made.**

- Tests: **166 passed, 1 skipped** (the skipped test is the gated HIL smoke
  test, `tests/hil/`, which requires `USV_HIL=1` on the Raspberry Pi)
- Static analysis: ruff / black / mypy all green
- Deterministic simulation: verified bit-identical statistics across runs
- End-to-end CLI mission: runs the full workflow and writes every artifact

Classification: **SOFTWARE VERIFIED / SIMULATED.**
HIL-TESTED, PHYSICALLY TESTED, WATER-TESTED: **all NOT PERFORMED.**
Real hardware drivers: **IMPLEMENTED and fake-injected-tested**, but every
physical parameter on the boat remains `TODO(HARDWARE_VALIDATION)`.

## 2. Verification evidence (exact commands + output)

### Test suite

```
> python -m pytest tests/ -q
166 passed, 1 skipped, 1 warning in 38.47s
```

Breakdown:
- `tests/unit/` — config, models, GIS/KML, coords/area, planner, PID, mixer,
  watchdog, failsafe, safety manager, home acquisition, persistence, UI,
  telemetry, camera, report statistics, CLI, navigation geometry.
- `tests/integration/` — executor lifecycles, E-stop, GNSS/echo/battery
  failsafes, **automatic return-home on battery-critical and thruster faults**,
  deterministic fault-injection step counts.
- `tests/simulation/` — full Application e2e, deterministic reproducibility,
  and the exact `main.py` GUI/headless workflow (`tests/simulation/test_main_workflow.py`).

### Static analysis

```
> python -m ruff check .
All checks passed!

> python -m black --check main.py src tests scripts
All done! 95 files would be left unchanged.

> python -m mypy src          (Success: no issues found in 59 source files)
> python -m mypy main.py      (with MYPYPATH=src: Success)
```

### End-to-end CLI (deterministic-sim mission)

```
> python main.py --simulate --headless --boundary missions/input/sample_survey.kml --line-spacing 50 --max-steps 60000
[PHASE 5/6] Pre-arm checks PASSED: GNSS healthy, battery voltage OK, thrusters present, mission loaded, home set
[PHASE 5/6] Motors ARMED - thrusters enabled, ready to run the survey.
[PHASE 6/6] Mission loop finished - final state: COMPLETED
[PHASE 6/6] Waypoints reached: 8/8
```

Artifacts written: `output/csv/<mission_id>/waypoints.csv`, `telemetry.csv`,
`summary.csv` (`auto_completed=True`), `output/reports/<mission_id>.json`, and
the SQLite records in `database/usv.db`. Reproducibility: re-run yields
identical statistics (proved by `tests/simulation/test_deterministic_sim.py`).

The GUI mission path is covered end to end by
`tests/simulation/test_main_workflow.py`, which drives the real
`main._run_gui` wiring (KML dialog call on the tkinter main thread, mission
on a background thread, shutting the window down on completion).

### CLI hardware self-test (`--hardware-test`, simulated HAL)

```
> python main.py --simulate --hardware-test
[PASS] GNSS lat=37.819906 lon=-122.478290 fix_q=1 sats=10 hdop=1.1
[PASS] Battery 24.00V 2.50A 100.0%
[PASS] Echo sounder
[PASS] Compass 0.7 deg
[PASS] Thrusters
[PASS] E-stop triggered=False
[PASS] Camera
Hardware self-test PASSED (simulated HAL)
```

## 3. Requirement satisfaction summary (full table in REQUIREMENTS_TRACEABILITY.md)

| Area | Software requirements | Satisfied |
|---|---|---|
| Mission planning & geometry | KML → validate → lawnmower (orientation/margin) → KML preview | ✅ planned area/track computed & tested |
| Report (section 33) | area, coverage, planned/actual track, waypoints, duration, positions, version | ✅ all fields present & tested |
| Lifecycle (section 16) | full state machine incl. MISSION_VALIDATED / HOME_ACQUIRING | ✅ |
| Safety | battery/GNSS/watchdog/E-stop failsafes + pre-arm + automatic return-home | ✅ sim-tested (incl. breakdown) |
| CLI (section 30) | mission runner + `--hardware-test` + output-CSV pipeline | ✅ |
| Determinism | seeded, single-reader, reproducible sim | ✅ |
| Persistence | SQLite missions/waypoints/depth/reports (+schema migration) | ✅ |
| Static analysis | ruff/black/mypy clean | ✅ |

## 4. Defects closed this pass

- **Illegal arming transition**: `app.arm()` previously raised
  `Illegal transition INIT -> ARMED`. `MissionExecutor.arm()` now walks
  `READY -> MISSION_LOADED -> MISSION_VALIDATED -> HOME_ACQUIRING -> ARMED`
  (idempotent when already armed) and `Application.arm()` starts the executor
  first. Covered by `tests/simulation/test_full_mission_sim.py`.
- **No automatic return-home on breakdown**: battery-critical and
  thruster-fault events, plus non-GNSS watchdog timeouts, now steer the boat
  back to the stored home position via `RETURNING_HOME`. Covered by
  `tests/integration/test_fault_injection.py`.
- **GUI file dialog off the tkinter main thread** could hang/flicker the
  display; the dialog now runs in `root.after(...)` on the main thread and the
  mission runs on a background thread so camera + telemetry stay live.
  Covered by `tests/simulation/test_main_workflow.py`.
- **SQLite cross-thread crash in GUI mode**: the mission thread used a
  connection created on the main thread
  (`sqlite3.ProgrammingError: SQLite objects created in a thread can only be
  used in that same thread`). `USVDatabase` now uses `check_same_thread=False`
  plus a re-entrant lock.
- **Stale docs/README**: references to deleted packaging
  (`pyproject.toml`, `pip install -e`, `usv-run`) and to superseded gap
  reports removed; install/run instructions updated to the single-`main.py`
  workflow.

## 5. NOT performed (honest list)

- [ ] Real GNSS/ESC/echo/battery/compass drivers exercised on the Pi
- [ ] Any sensor read on physical hardware
- [ ] Physical E-stop verification
- [ ] ESC endpoints / neutral / direction bench test
- [ ] HIL harness run (`tests/hil/` exists but is gated by `USV_HIL=1`)
- [ ] Bench / controlled-water / autonomous-water missions
- [ ] On-water PID tuning

## 6. Verdict

> **The project is code-complete for hardware validation.** It is NOT
> hardware-ready, NOT HIL-tested, NOT physically tested, and NOT water-tested.
> Any other characterization would be false.