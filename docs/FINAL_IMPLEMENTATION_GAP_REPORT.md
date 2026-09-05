# Final Implementation Gap Report

**Status classification vocabulary** (used consistently across this repo):

| Class | Meaning |
|---|---|
| **SOFTWARE VERIFIED** | Implemented and verified by automated tests / static analysis only. No device involvement. |
| **SIMULATED** | Implemented and exercised against the software-in-the-loop simulated HAL. |
| **HARDWARE-READY** | Implementation is complete and correct against its HAL contract, but the physical device / interface has not been exercised. |
| **HIL-TESTED** | Exercised against real hardware under a hardware-in-the-loop harness. |
| **PHYSICALLY TESTED** | Exercised on the real physical build (non-water bench tests). |
| **WATER-TESTED** | Exercised in a controlled or autonomous water environment. |

> **Honest headline:** the software stack is **SOFTWARE VERIFIED / SIMULATED**.
> It is **NOT** HIL-tested, physically tested, or water-tested. No claim of
> hardware or commercial readiness is made anywhere in this repository.

---

## 1. Component status

| Component | Module(s) | Status | Notes |
|---|---|---|---|
| Config (versioned, layered YAML) | `config/schema.py`, `config/*.yaml` | SOFTWARE VERIFIED / SIMULATED | Schema v2; layered section overrides tested |
| Data models (state, records, report) | `models/core.py` | SOFTWARE VERIFIED | `MISSION_VALIDATED` added; report fields §33 added |
| GIS: KML import/export | `gis/kml_io.py` | SOFTWARE VERIFIED / SIMULATED | stdlib parser; Polygon/LineString export |
| GIS: polygon validation/repair | `gis/validation.py` | SOFTWARE VERIFIED | shapely path + pure-Python fallback tested |
| GIS: coordinates, **area**, **track length** | `gis/coords.py` | SOFTWARE VERIFIED | `polygon_area_m2`, `polyline_length_m` added & tested |
| Mission planner (lawnmower) | `mission/planner.py` | SOFTWARE VERIFIED / SIMULATED | `orientation_deg` + `margin_m` now honored & tested |
| Mission executor (state machine, control) | `mission/executor.py` | SOFTWARE VERIFIED / SIMULATED | lifecycle incl. `MISSION_VALIDATED`; report stats fixed |
| Failsafe lifecycle | `safety/failsafe.py` | SOFTWARE VERIFIED | deterministic transition table + tests |
| Active safety (debounce/hyst) | `safety/safety_manager.py` | SOFTWARE VERIFIED | rule-time determinism tested |
| Watchdog | `safety/watchdog.py` | SOFTWARE VERIFIED | tested |
| Control (PID, mixer, estimator) | `control/` | SOFTWARE VERIFIED / SIMULATED | sim-tuned defaults only; **field gains unknown** |
| Home acquisition | `navigation/home_acquisition.py` | SOFTWARE VERIFIED / SIMULATED | validated mean + std-dev |
| SQLite persistence | `persistence/db.py` | SOFTWARE VERIFIED | schema migration added; report fields persisted |
| Camera manager | `camera/camera_manager.py` | SOFTWARE VERIFIED / SIMULATED | sim frame only; real picamera2 = `TODO(HARDWARE_VALIDATION)` |
| UI (headless/terminal/dispatcher) | `ui/renderer.py` | SOFTWARE VERIFIED | UI now reads cached executor snapshots (single-reader fix) |
| Telemetry (UDP) | `telemetry/sender.py` | SOFTWARE VERIFIED | disabled by default; UDP framing untested on network |
| Diagnostics snapshot | `diagnostics/` | SOFTWARE VERIFIED | tested |
| Application wiring + lifecycle | `application.py` | SOFTWARE VERIFIED / SIMULATED | end-to-end sim path tested |
| CLI: mission runner | `cli.py`, `main_cli.py`, `main.py` | SOFTWARE VERIFIED / SIMULATED | `usv-run` + `python main.py` |
| CLI: `--hardware-test` | `cli.py` | SOFTWARE VERIFIED / SIMULATED | new self-test mode; simulated HAL exercise only |
| Simulated HAL (kinematics + faults) | `hal/simulated.py` | SOFTWARE VERIFIED | per-subsystem seeded RNG streams; deterministic |
| **Real GNSS driver** (NMEA/serial) | `hal/interfaces.py` stub | **NOT IMPLEMENTED** | `TODO(HARDWARE_VALIDATION)` |
| **Real ESC/thruster driver** | `hal/interfaces.py` stub | **NOT IMPLEMENTED** | `TODO(HARDWARE_VALIDATION)`; ESC protocol unknown |
| **Real echo-sounder driver** | `hal/interfaces.py` stub | **NOT IMPLEMENTED** | `TODO(HARDWARE_VALIDATION)`; protocol generic |
| **Real battery-monitor driver** | `hal/interfaces.py` stub | **NOT IMPLEMENTED** | `TODO(HARDWARE_VALIDATION)`; I2C registers unconfirmed |
| **Real compass driver** | `hal/interfaces.py` stub | **NOT IMPLEMENTED** | `TODO(HARDWARE_VALIDATION)`; no magnetometer part |
| **Hardware E-stop cut** | — | **NOT WIRED** | software E-stop only; hard-wired thruster cut required |
| **Field PID tuning** | `control/` | **NOT DONE** | sim-safe defaults only; on-water tuning required |
| **HIL / physical / water tests** | `tests/hil/` | **NOT PERFORMED** | empty directory; see README |

---

## 2. Known defects fixed in this pass

| ID | Defect | Fix |
|---|---|---|
| H | `planned_area_m2 = 0.0` hardcoded in `build_report` → `coverage_pct` always 0 | `build_report` now computes polygon area via `polygon_area_m2`; covered area via shoelace of raw track; both reported |
| I | track length only raw (GNSS-noise-inflated), no explicit policy | `planned_track_length_m` (from waypoint path) and `actual_track_length_m` (raw) reported as **separate explicit metrics**; doc + tests |
| §33 | report lacked waypoint progress, duration, completion %, start/end/home position, software/config version | fields added to `SurveyStatistics`/`MissionReport` + persisted (+ DB migration) |
| §16 | `MISSION_VALIDATED` lifecycle state missing | added to `VehicleState`, transition table, executor, application |
| §30 | no CLI `--hardware-test` mode | added; runs HAL self-test table |
| Plan | `survey_orientation_deg` / `boundary_margin_m` defined but unused | planner now honors both (tested) |
| Determinism | UI/telemetry thread read sensors directly → perturbed shared sim RNG | control loop is the single reader; UI consumes cached snapshot; per-subsystem seeded RNG streams |
| J | stale `output/reports/*.json`, `missions/planned/*.kml` ("RUNNING" artifacts) | removed; gitignored regenerated artifacts |
| DB | old `mission_reports` schema lacked new columns | `_migrate_report_schema()` adds columns on connect |

---

## 3. Simulation realities (what the sim does and does NOT prove)

- The simulated HAL has **no physics**: speed follows thrust linearly, heading
  follows differential turn rate; there is no water drag, waves, current, or
  hull dynamics. **Nothing about control gains transfers to the water.**
- Home acquisition in simulation uses the same GNSS noise model as the rest of
  the sim; a real home fix on water will be worse in practice.
- Raw GNSS track length in the sim is dominated by the injected 1 m position
  noise — `actual_track_length_m` is therefore an upper bound, not a nav
  quality metric. The real vehicle will need a position filter or the metric
  must be defined over downsampled/filtered fixes.
- The full-application mission (`main.py --simulate`) and the deterministic
  e2e tests prove the **software lifecycle** end-to-end: load → validate →
  home → arm → run → report, and that the same seed reproduces the same
  statistics bit-for-bit.

---

## 4. Total bodies of evidence

```
> python -m pytest tests/ -q
96 passed in ~14s

> python -m ruff check .
All checks passed!

> python -m black --check .
All done! (68 files unchanged)

> python -m mypy src/usv --ignore-missing-imports
Success: no issues found in 43 source files
```

Coverage: see `FINAL_ENGINEERING_VERIFICATION_REPORT.md` for the measured
table (run `python -m pytest --cov=usv tests/ -q` to reproduce).

---

## 5. What must happen before any on-water operation

1. Implement real HAL drivers (GNSS/ESC/echo/battery/compass) against
   **verified physical specs** — none are fabricated in this repo; every
   unknown is `TODO(HARDWARE_VALIDATION)`.
2. Bench-test ESC PWM endpoints, neutral, and direction with the SAME ESC model.
3. Wire a **hardware** emergency-stop that cuts thruster power independently.
4. Acquire and field-validate home position quality; add a real magnetometer.
5. Field-tune PID gains on water; do not trust sim defaults.
6. HIL test on the actual Pi + driver board before powering thrusters.
7. Run controlled-water tests, then autonomous-water tests.

None of (1)–(7) has been done. **The project is software-complete for hardware
validation — nothing more.**