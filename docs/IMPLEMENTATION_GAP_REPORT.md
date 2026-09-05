# Implementation Gap Report

Status of the autonomous bathymetry USV software stack relative to the
commercial-grade target. This report is honest: anything not physically tested
is called out. The work order was: inspect repo → run existing tests → write a
gap report → fix architecture → phase-by-phase implementation → full test
suite + static analysis + final report.

> **Updated (2026-09-05):** the fixes described in the follow-up
> [`FINAL_IMPLEMENTATION_GAP_REPORT.md`](FINAL_IMPLEMENTATION_GAP_REPORT.md)
> are now landed and verified (Report §33 fields, `MISSION_VALIDATED`, planner
> orientation/margin, deterministic sim, CLI `--hardware-test`, DB migration,
> stale-artifact cleanup, 96 tests passing). The component tables in this
> legacy report remain accurate as a baseline; use the final reports for the
> current state.

---

## 1. Environment

- Python `3.14.6` (repo declares `>=3.10`).
- A conflicting global `usv` package (v2026.1) shadowed our namespace. It was
  **uninstalled** (`pip uninstall usv -y`) and `usv-bathymetry` reinstalled
  editable. A clean environment may re-hit this; `pip uninstall usv -y` first.
- Ruff, Black, mypy, pytest all run clean (see §4).

## 2. What is implemented (simulation-verified)

| Area | Module(s) | Status |
|---|---|---|
| Config (versioned, layered YAML) | `config/schema.py` + `config/*.yaml` | ✅ |
| Data models | `models/core.py` | ✅ |
| GIS (KML parse, validation, coords, planning export) | `gis/` | ✅ |
| HAL interfaces (Protocols) | `hal/interfaces.py` | ✅ (stubs for real HW) |
| Simulated hardware (kinematics + fault injection) | `hal/simulated.py` | ✅ |
| Mission planner (lawnmower) | `mission/planner.py` | ✅ |
| Mission executor (state machine, control, failsafe) | `mission/executor.py` | ✅ |
| Failsafe lifecycle | `safety/failsafe.py` | ✅ |
| Active safety monitoring (debounce/hyst) | `safety/safety_manager.py` | ✅ |
| Watchdog | `safety/watchdog.py` | ✅ |
| PID, thrust mixer, state estimator | `control/` | ✅ |
| Home acquisition | `navigation/home_acquisition.py` | ✅ |
| Navigation geometry | `navigation/geometry.py` | ✅ |
| SQLite persistence | `persistence/db.py` | ✅ |
| Camera manager | `camera/camera_manager.py` | ✅ (sim) |
| UI (headless + terminal, dispatcher) | `ui/renderer.py` | ✅ |
| Telemetry (UDP, optional) | `telemetry/sender.py` | ✅ |
| Diagnostics snapshot | `diagnostics/` | ✅ |
| Application wiring + lifecycle | `application.py` | ✅ |
| CLI (`main.py`, `usv-run`) | `cli.py`, `main_cli.py` | ✅ |
| Structured logging | `logging/structured_logger.py` | ✅ |

## 3. What is NOT implemented / NOT proven

| Item | Why | Impact |
|---|---|---|
| Real GNSS driver (pyserial) | not written | cannot run on hardware |
| Real ESC/thruster driver | not written; ESC control interface unknown | cannot run on hardware |
| Real echo-sounder driver | sensor protocol unknown (`generic` only) | no real depth data |
| Real battery-monitor driver | I2C registers unconfirmed | no real voltage |
| Real compass driver | no part specified | fallback to GNSS course only |
| Hardware-linked E-stop cut | not wired | software E-stop only |
| Field tuning of PID | config are simulation-safe defaults only | needs on-water tuning |
| Physical test evidence | none | everything below is sim-only |

> **These are NOT gaps that can be closed by code alone** — they require
> physical hardware, confirmed datasheets, bench tests, and field trials. They
> are recorded as `TODO(HARDWARE VALIDATION)` in the source.

## 4. Verification results (exact commands + output)

All commands run from the repo root `C:\Users\DELL\VS_CODE\usv`.

```
> python -m pytest tests/ -q
72 passed in 9.42s

> python -m ruff check .
All checks passed!

> python -m black --check .
All done! ✨ 🍰 ✨ 67 files would be left unchanged.

> python -m mypy src/usv --ignore-missing-imports
Success: no issues found in 43 source files
```

### Test coverage breakdown
- `tests/unit/`: config, GIS/KML, PID, thrust mixer, watchdog, failsafe
  lifecycle, navigation geometry, home acquisition, safety manager,
  persistence, UI, telemetry, camera.
- `tests/integration/`: mission executor lifecycle, E-stop safe-hold, GNSS
  failsafe, fault injection (battery low, echo timeout, return-home).
- `tests/simulation/`: full simulated mission from KML to report.

### Test coverage measurement
```
> python -m pytest --cov=usv tests/ -q     # run to confirm current coverage figure
```
(Install `pytest-cov` if not present to obtain the numeric percentage.)

## 5. Known limitations & recommended next steps

1. **Speed controller feed-forward**: `_speed_to_forward` adds a feed-forward
   term (`commanded_speed / max_speed * 100`) so the simulation cruises near
   the commanded speed; the PID trims residual. Gains must still be re-tuned on
   water. **Do not trust the default gains for real operation.**
2. The lawnmower planner currently rasterizes along lines of constant latitude;
   `survey_orientation_deg` and `boundary_margin_m` are defined but not yet
   applied. Extend the planner if orientation-aware coverage is required.
3. Camera recording writes to `./output/video`; verify Pi storage capacity and
   use libcamera/picamera2 on device.

### Recommended real-hardware path (each is its own work item)
1. Implement `GNSSInterface` with `pyserial` NMEA (parse GGA/RMC/VTG).
2. Confirm ESC control signal; implement `ThrusterInterface`.
3. Identify echo sounder; implement its protocol in `EchoSounderInterface`.
4. Implement `BatteryMonitorInterface` with `smbus2`.
5. Wire a hardware emergency-stop that cuts thruster power independently.
6. Add a real compass; validate heading vs. GNSS course.
7. Add a faul-tolerance/soak test harness for the on-device UI and logs.
8. On-water PID tuning + mission soak test before any "commercial ready" claim.