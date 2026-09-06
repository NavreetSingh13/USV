# Requirements Traceability Matrix

Maps every top-level requirement of the autonomous bathymetry USV to its
implementation (module) and verification (test). Status legend:

- **SW** = software-verifiable; satisfied and tested.
- **HW** = requires real hardware; satisfied only at the HAL-contract level
  (`HARDWARE-READY`), real driver = `TODO(HARDWARE_VALIDATION)`.
- **OPEN** = not satisfied.

---

## A. System & mission

| Req | Requirement | Status | Implementation | Verification |
|---|---|---|---|---|
| A1 | Load a survey boundary from KML | SW | `gis/kml_io.parse_kml_polygon` | `tests/unit/test_kml_io.py` |
| A2 | Repair/validate boundary polygon | SW | `gis/validation.validate_and_repair_polygon` | `tests/unit/test_gis.py` |
| A3 | Plan a lawnmower survey path | SW | `mission/planner.plan_lawnmower_path` | `tests/unit/test_planner.py` |
| A4 | Apply survey orientation / boundary margin | SW | planner `orientation_deg`, `margin_m` | `tests/unit/test_planner.py` |
| A5 | Validate mission before execution | SW | `MISSION_VALIDATED` state + `executor.validate_mission` | `tests/unit/test_failsafe.py` |
| A6 | Acquire stable home position | SW | `navigation/home_acquisition.HomeAcquisitor` | `tests/unit/test_home_acquisition.py` |
| A7 | Deterministic mission reproducibility | SW | seeded per-subsystem sim RNGs; single-reader sensors | `tests/simulation/test_deterministic_sim.py` |
| A8 | Report planned vs actual track length | SW | `SurveyStatistics.planned/actual_track_length_m` | `tests/unit/test_report_statistics.py` |
| A9 | Report survey area + coverage | SW | `polygon_area_m2`, `coverage_pct` | `tests/unit/test_report_statistics.py` |
| A10 | Generate JSON mission report | SW | `executor.build_report`, `MissionReport.to_dict` | `tests/unit/test_report_statistics.py` |
| A11 | Persist mission/report/depth to SQLite | SW | `persistence/db.py` | `tests/unit/test_persistence.py` |

## B. Control & guidance

| Req | Requirement | Status | Implementation | Verification |
|---|---|---|---|---|
| B1 | Heading hold via PID | SW(sim) | `control/pid.py`, `executor.step` | `tests/unit/test_pid.py` |
| B2 | Differential thrust mixing | SW | `control/thrust_mixer.py`, `executor._mix` | `tests/unit/test_thrust_mixer.py` |
| B3 | Speed feed-forward + PID trim | SW(sim) | `executor._speed_to_forward` | integration tests |
| B4 | Waypoint capture radius | SW | `executor.step` | integration tests |
| B5 | Return-to-home on survey complete **and automatic return on breakdown** (navigable critical fault with known home) | SW | `executor` RETURNING_HOME path, `_begin_return_home` | `tests/integration/test_fault_injection.py` |
| B6 | Navigation geometry (bearing/heading/cross-track) | SW | `navigation/geometry.py` | `tests/unit/test_navigation_geometry.py` |
| B7 | State estimation | SW | `control/state_estimator.py` | unit tests |
| B8 | PID gains field-tuned | OPEN | `control/pid.py` defaults are sim-safe | — needs water |

## C. Safety

| Req | Requirement | Status | Implementation | Verification |
|---|---|---|---|---|
| C1 | Mission lifecycle state machine | SW | `safety/failsafe.py` | `tests/unit/test_failsafe.py` |
| C2 | Battery low/critical failsafe | SW(sim) | `executor._setup_safety_rules` | `tests/integration/test_fault_injection.py` |
| C3 | GNSS stale/missing failsafe | SW(sim) | safety rules + `_gnss_age` | `tests/integration/test_executor_integration.py` |
| C4 | Watchdog timeout (GNSS/echo) | SW | `safety/watchdog.py` | `tests/unit/test_watchdog.py` |
| C5 | Emergency stop handling | SW(sim) | `executor.step` E-stop branch | `tests/integration/test_fault_injection.py` |
| C6 | Debounce + hysteresis on rules | SW | `safety/safety_manager.py` | `tests/unit/test_safety_manager.py` |
| C7 | Motor cut on critical fault; **automatic return-home for navigable critical faults** (battery/thruster/watchdog) | SW(sim) | `executor._on_safety_event`, `_begin_return_home` | `tests/integration/test_fault_injection.py` |
| C8 | Hard-wired emergency stop | OPEN | not wired; software only | `docs/HARDWARE_ASSUMPTIONS.md` |
| C9 | Pre-arm checks | SW | `application.pre_arm_checks` | full-sim + CLI tests |

## D. Hardware abstraction

| Req | Requirement | Status | Implementation | Verification |
|---|---|---|---|---|
| D1 | HAL Protocols for all devices | SW | `hal/interfaces.py` | runtime_checkable; consumed by executor |
| D2 | Simulated hardware (kinematics + fault injection) | SW | `hal/simulated.py` | unit/integration/sim tests |
| D3 | Real GNSS driver (NMEA/serial) | HW (`TODO`) | `hal/real/nmea_gnss.py` — implemented, unvalidated | fake-injected unit tests |
| D4 | Real ESC/thruster driver | HW (`TODO`) | `hal/real/` servo-PWM via pigpio — implemented, unvalidated | fake-injected unit tests |
| D5 | Real echo-sounder driver | HW (`TODO`) | `hal/real/` — implemented, unvalidated | fake-injected unit tests |
| D6 | Real battery monitor (I2C) | HW (`TODO`) | `hal/real/ina226_battery.py` — implemented, unvalidated | fake-injected unit tests |
| D7 | Real compass driver | HW (`TODO`) | `hal/real/` — implemented, unvalidated | fake-injected unit tests |
| D8 | CLI `--hardware-test` self-test | SW(sim) | `cli._run_hardware_test` | `tests/unit/test_cli.py` |

## E. Software quality

| Req | Requirement | Status | Implementation | Verification |
|---|---|---|---|---|
| E1 | Automated unit tests | SW | `tests/unit/*` | `pytest` |
| E2 | Integration tests (executor ↔ sim HAL) | SW | `tests/integration/*` | `pytest` |
| E3 | End-to-end simulation tests | SW | `tests/simulation/*` | `pytest` |
| E4 | Deterministic fault injection | SW | seeded RNG + fault flags | `test_fault_injection.py` |
| E5 | Lint (ruff) | SW | project tooling (no packaging config; see README) | `ruff check .` |
| E6 | Format (black) | SW | project tooling | `black --check .` |
| E7 | Type check (mypy) | SW | project tooling | `mypy src` |
| E8 | Test coverage tracked | SW | `pytest-cov` | `pytest --cov=usv tests/` |
| E9 | HIL test harness | OPEN | `tests/hil/test_real_hardware_smoke.py` exists, gated by `USV_HIL=1` | runs on the Pi only |
| E10 | Requirements traceability | SW | this file | review |

## F. Non-functional & honesty

| Req | Requirement | Status | Implementation | Verification |
|---|---|---|---|---|
| F1 | No fabricated hardware specs | SW | every unknown = `TODO(HARDWARE_VALIDATION)` | `docs/HARDWARE_ASSUMPTIONS.md` |
| F2 | Real-vs-simulated distinction | SW | status legend of this file + `docs/HARDWARE_READINESS.md` | review |
| F3 | No claim of water readiness | SW | README + `docs/HARDWARE_READINESS.md` explicitly disclaim | review |
| F4 | Safety checks never disabled | SW | no test/skip disables safety logic | review |

---

## G. Section 33 — final report fields (all SW)

| Field | In model | Test |
|---|---|---|
| `planned_area_m2` | `SurveyStatistics` | `test_report_statistics` |
| `covered_area_m2` (+ `coverage_pct`) | `SurveyStatistics` | `test_report_statistics` |
| `planned_track_length_m` | `SurveyStatistics` | `test_report_statistics` |
| `actual_track_length_m` | `SurveyStatistics` | `test_report_statistics` |
| `num_depth_samples` / `avg_depth_m` | `SurveyStatistics` | `test_report_statistics` |
| `num_waypoints_total/reached` | `SurveyStatistics` | `test_report_statistics` |
| `survey_completion_pct` | `SurveyStatistics` | `test_report_statistics` |
| `mission_duration_s` | `SurveyStatistics` | `test_report_statistics` |
| `software_version` | `MissionReport` | `test_report_statistics` |
| `config_schema_version` | `MissionReport` | `test_report_statistics` |
| `start_position/end_position/home_position` | `MissionReport` | `test_report_statistics` |
| `final_state` + `faults[]` | `MissionReport` | full-sim tests |

## H. Section 16 — lifecycle states (all SW)

| State | In `VehicleState` | Transition root |
|---|---|---|
| INIT, SELF_TEST, READY | yes | `safety/failsafe.py` |
| MISSION_LOADED **→ MISSION_VALIDATED** → HOME_ACQUIRING | yes | failsafe test |
| ARMED, RUNNING | yes | executor integration |
| PAUSED, DEGRADED, RECOVERY_REQUESTED | yes | failsafe test |
| RETURNING_HOME, SAFE_HOLD, RECOVERED | yes | failsafe test |
| COMPLETED, ABORTED, FAILSAFE, SHUTDOWN | yes | failsafe + sim tests |