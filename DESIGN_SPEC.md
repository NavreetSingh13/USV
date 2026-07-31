# Autonomous Bathymetry USV — Software Engineering Design Specification

**Platform:** Raspberry Pi 5 (no flight controller) - GNSS (RadioLink M10N SE100) - Dual ESC/thruster differential drive - Echo sounder
**Document type:** Commercial-grade engineering design specification
**Status:** v0.1 draft architecture + reference implementation

---

## 1. System Overview & Workflow

```
KML boundary --> Boundary Validation --> Mission Planner --> Planned-route KML
     --> Mission Executor (RPi5) --> [Nav/Control/Sensors loop] --> Logs + Bathymetry DB
     --> Post-mission Reporting
```

The Raspberry Pi 5 is the sole onboard computer. There is no flight controller;
all state estimation, control, and safety logic run in the Pi's software stack.
Every timing-sensitive loop (PID control, ESC PWM output, watchdog) is handled
by the software directly rather than delegated to autopilot firmware.

## 2. Subsystem Boundaries

| Subsystem | Responsibility | Does NOT do |
|---|---|---|
| GIS/Mission Planning | Import/validate boundary, generate survey path, export mission KML | Sensor I/O, control |
| Hardware Abstraction (HAL) | Typed interfaces to GNSS, ESC, echo sounder, battery/power | Business logic, mission logic |
| Navigation/Control | State estimation, heading control, differential thrust PID | GIS parsing |
| Mission Executor | Orchestrates mission state machine, ties control+sensors+logging together | Direct hardware access (goes through HAL) |
| Safety/Watchdog | Fault detection, failsafe state transitions | Mission planning |
| Logging/Diagnostics | Structured logs, health snapshots, reporting | Control decisions |

Each subsystem communicates only through defined interfaces (Python Protocols/ABCs),
enabling hardware simulation for testing via Dependency Injection.

## 3. Hardware & Communication Interfaces

| Device | Bus | Notes |
|---|---|---|
| RadioLink M10N SE100 GNSS | UART (NMEA0183/UBX) | 9600-115200 baud, pyserial |
| ESC x2 | PWM (RPi GPIO or PCA9685 over I2C) | 50Hz servo-style pulses, 1000-2000us |
| Echo sounder | UART or I2C | NMEA DBT/DPT sentences or raw range |
| Battery/power monitor | I2C (INA219/INA260) | Voltage, current, remaining capacity |
| Telemetry | UDP/Ethernet or Wi-Fi socket | JSON/MessagePack packets |
| E-stop | GPIO interrupt (active-low) | Hardware-latched, polled + interrupt-driven |
| Status LEDs | GPIO | Pattern per health state |
| Storage | SD card + optional USB | Rotated structured logs, mission DB (SQLite) |

All hardware access sits behind `hal.interfaces.*` Protocols so control/mission
code never imports `RPi.GPIO`/`serial` directly, enabling full software-in-the-loop testing.

## 4. Software Architecture (Modules)

```
src/usv/
  config/       - dataclass schemas + YAML loader + validation
  hal/          - GNSS, ESC, echo sounder, battery interfaces + sim/real impls
  models/       - Mission, Waypoint, SurveyArea, GNSSRecord, DepthRecord,
                  TelemetryPacket, HealthStatus, MissionReport (dataclasses)
  gis/          - KML/KMZ/GeoJSON/Shapefile I/O, WGS84<->UTM, polygon validation/repair
  control/      - PID controller, differential-thrust mixer, state estimator
  mission/      - lawnmower-path planner, mission state machine executor
  safety/       - watchdog, failsafe state machine
  logging/      - structured JSON logger with rotation
  diagnostics/  - health monitor aggregator
```

Dependency direction: `mission` -> `control`, `gis`, `hal`, `safety`, `logging`.
No lower-layer module depends on `mission` (Dependency Inversion / layered architecture).

## 5. Engineering Principles Applied

- SOLID: HAL defined as Protocols (Interface Segregation); executor receives
  dependencies via constructor injection, not globals.
- Dataclasses + type hints throughout `models/` for a self-documenting,
  serializable data model (`asdict()` -> JSON/YAML/SQLite row).
- Exception hierarchy: `USVError` base, with `HardwareFaultError`,
  `MissionValidationError`, `ConfigError`, `GISError` subclasses.
- Structured logging via a single `StructuredLogger` emitting JSON lines,
  tagged by subsystem, with rotation and retention config.
- Static analysis / formatting: ruff + black + mypy recommended in CI.

## 6. Safety Architecture (Conceptual Failsafe)

States: `INIT -> READY -> RUNNING -> {DEGRADED, FAILSAFE} -> SAFE_HOLD -> RECOVERED|ABORTED`

- Fault detection: watchdog thread checks heartbeat timestamps from each
  subsystem (GNSS fix age, echo sounder last-sample age, ESC telemetry, CPU load).
- On fault: thrusters commanded to zero thrust, mission paused, log buffer flushed.
- Data preservation: append-only, fsync'd log writes so a crash mid-mission
  does not lose prior samples.
- Operator notification: telemetry sends a `HealthStatus` packet with fault
  code + severity on every state change.
- Recovery: operator sends explicit resume command; sensors re-validated
  before returning to `RUNNING`.

## 7. Data Model (summary)

- `Mission(id, name, survey_area, waypoints[], planned_speed, created_at)`
- `Waypoint(lat, lon, index, leg_type)`
- `SurveyArea(polygon: List[LatLon], crs)`
- `GNSSRecord(timestamp, lat, lon, alt, fix_quality, hdop, num_sats)`
- `DepthRecord(timestamp, depth_m, lat, lon, quality)`
- `TelemetryPacket(timestamp, position, heading, speed, battery_pct, state)`
- `HealthStatus(timestamp, subsystem, status, fault_code, message)`
- `MissionReport(mission_id, start, end, distance_covered, area_covered, avg_depth, faults[])`

## 8. Testing Strategy

| Level | Tooling | Scope |
|---|---|---|
| Unit | pytest | PID, coordinate transforms, GIS validation, mission planner |
| Integration | pytest + simulated HAL | Executor state machine vs `SimulatedHardware` |
| HIL | bench harness | Real ESC/GNSS/echo sounder on RPi5 |
| Fault injection | pytest fixtures | Watchdog/failsafe transitions |
| Endurance | long-run sim replay | Memory/CPU stability over hours |

## 9. Risk Analysis (excerpt)

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| GNSS fix loss mid-survey | Medium | High | Dead-reckoning hold + failsafe pause |
| ESC PWM jitter under Python GC | Medium | Medium | Use PCA9685 HW PWM, not bit-banged GPIO |
| SD card corruption on power loss | Low-Med | High | Journaled writes, periodic fsync, redundant log copy |
| Self-intersecting imported polygon | Medium | Low | shapely validation + auto-repair, operator confirmation |

## 10. Future Extensibility

- Swap `SimulatedHardware` for a ROS2 node wrapper without touching `mission`/`control`.
- Multi-vehicle fleet coordination via a fleet-sync interface extension.
- Pluggable path-planning strategies (lawnmower implemented; contour-following,
  adaptive re-survey as future strategies behind the same interface).

---
*This document defines architecture and responsibilities. See `src/usv/` for the
reference implementation of core modules.*
