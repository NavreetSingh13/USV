# Safety

Purpose of this document: state the **safety model** the software implements,
what is verified, and — crisply — what is **not** yet in place physically.
This is an engineering-safety document for an unmanned surface vehicle; treat
it seriously.

## 1. Safety layering

Safety is layered, in decreasing order of priority:

1. **Physical E-stop** (hardware): a direct, hard-wired break of thruster
   power. **NOT IMPLEMENTED / NOT WIRED.** Software cannot substitute.
2. **Software E-stop handling**: on `estop.is_triggered()`, the executor zeroes
   thrust and enters `FAILSAFE → SAFE_HOLD`. Implemented; sim-tested.
3. **Failsafes** (automatic): battery, GNSS stale/missing, sensor watchdog,
   mission timeout. Implemented; sim-tested.
4. **Operator arming** (pre-arm checks): the app refuses to arm unless GNSS,
   battery, thrusters, mission, and home are healthy. Implemented; tested.
5. **Return-to-home**: on survey complete or operator request, the vehicle
   navigates back to the acquired home. Implemented; sim-tested.

## 2. Implemented & verified (simulated)

| Mechanism | Trigger | Reaction | Verified |
|---|---|---|---|
| E-stop | `EStopInterface.is_triggered()` | thrust zero + SAFE_HOLD | integration test |
| Battery critical | voltage ≤ `battery_critical_v` | critical fault → thrust zero | integration test |
| Battery warning | voltage ≤ `warning` (hysteresis) | warning event | safety-manager test |
| GNSS stale | last fix age > `gnss_stale_timeout_s` | critical → thrust zero | integration test |
| GNSS missing | no fix ever | warning; no movement while RUNNING | integration test |
| Echo timeout | no depth for `echo_timeout_s` | watchdog → thrust zero | integration test |
| Heading timeout | compass silent | degraded | watchdog test |
| Pre-arm | unhealthy sensor / no mission / no home | block arming | CLI/full-sim |

Debounce and hysteresis (to prevent toggling) are implemented in
`safety/safety_manager.py` and unit-tested.

## 3. Safety invariants (tested)

- **Thrust zeroing:** every critical reaction path calls `thrusters.stop()` and
  asserts `last_left == last_right == 0.0` in tests.
- **Single reader:** only the control loop reads GNSS/compass; UI/telemetry use
  snapshots — this avoids cross-reader corruption on a real serial/I2C bus.
- **Deterministic debounce:** the safety clock is the executor's simulation
  clock; verified stable across runs.

## 4. NOT yet in place (open items)

1. Hardware emergency stop that physically cuts thruster power. **Software
   confirmation is not an emergency stop.**
2. Real-driver verification of any safe state (no real GNSS/ESC/echo/battery
   has been exercised).
3. External watchdog / heartbeat to a ground operator.
4. Low-speed heading validity (GNSS course is invalid at ~0 speed; needs a
   magnetometer).
5. Water-current and dead-reckoning protection beyond the fail-safe model.

## 5. Operational rules for first power/water (MANDATORY)

1. First power: bench only. No thrust until ESC endpoints, neutral, and
   direction are verified on the same ESC model and logged.
2. Verify the physical E-stop cuts power **before** any software test with
   powered thrusters.
3. Keep a line tether and a second operator on any first-controlled-water run.
4. Treat `actual_track_length_m` and any sim-tuning gain as unverified on real
   water.
5. Do not arm if home acquisition fails, HDOP > configured max, or satellites
   < configured minimum.

## 6. Safety parameter table (config → purpose)

See `config/safety.yaml` + `config/battery.yaml` + `HARDWARE_ASSUMPTIONS.md`.
Critical thresholds (`battery_warning_threshold_v`, `battery_critical_threshold_v`)
are **documented assumptions**, not measured cell chemistry — verify on the
actual battery before use.