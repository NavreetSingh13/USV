# Hardware Assumptions (MUST be verified)

This document records **every assumption** the software makes about the physical
build. **None of these have been tested on real hardware.** The software ships
with a simulated HAL (`usv.hal.simulated`) that runs correctly in simulation,
and real HAL drivers (`usv.hal.real`) implemented against the Protocols in
`usv.hal.interfaces` — but they apply to the physical build only after the
assumptions below are verified.

> ⚠️ Nothing in this stack has been exercised on the physical Raspberry Pi 5
> build. Any claim of "commercial-ready" is invalid until the items below are
> validated on the actual hardware using the real drivers.

> Current status: see [`VERIFICATION_REPORT.md`](VERIFICATION_REPORT.md)
> and [`HARDWARE_READINESS.md`](HARDWARE_READINESS.md). This document is the
> authoritative ledger of *unverified* physical parameters — every row below
> remains a `TODO(HARDWARE_VALIDATION)` until measured on real hardware.

---

## 1. GNSS — RadioLink M10N (SE100)

| Parameter | Value in config | Status |
|---|---|---|
| UART device | `/dev/ttyAMA0` | assumes BCM GPIO TXD/RXD |
| Baud rate | `115200` | **verify** with a serial terminal first |
| NMEA protocol | GGA/RMC/VTG parsing | must match module output |
| Fix quality 1 = GPS | `min_fix_quality: 1` | okay for GPS; RTK would use 4/5 |
| Min satellites | `min_satellites: 6` | verify antenna view |
| `heading_valid` | `false` | compass is a separate sensor; NOT the GNSS course |

**Open items**
- Confirm which GNSS strings the M10N actually emits and parse only those.
- The real NMEA driver lives at `usv.hal.interfaces.GNSSInterface`; it is not
  implemented against `pyserial` yet (`TODO(HARDWARE VALIDATION)`).

## 2. Thrusters & ESCs — 2x 50 A bidirectional ESC + 2x 860 KV T60 CW/CCW

| Parameter | Value in config | Status |
|---|---|---|
| PWM channel left/right | ESC output `0`/`1` | verify both RPi servo pins |
| PWM frequency | `50 Hz` | servo-style; bidirectional ESCs may differ |
| Min/neutral/max pulse | `1100 / 1500 / 1900 us` | **guess only** — bench-test |
| Ramp rate | `100 %/s` | tuning value |
| Direction (CW/CCW) | `motor_invert_*: false` | **verify after wiring** |
| Mixing | `differential` | matches dual-thruster differential drive |

**Open items**
- Bidirectional ESCs often take an analog voltage or a S.Bus-style signal, NOT
  a servo PWM. Verify the actual control interface for **your** ESC before use.
- The `ThrusterInterface` implementation must map controller `-100..100%` to
  the ESC's signal with a verified neutral dead zone.
- Real driver (`hal/real/servo_pwm_thrusters.py`) is implemented but **not
  validated** — pulse endpoints/direction are `TODO(HARDWARE_VALIDATION)`.

## 3. Echo Sounder

| Parameter | Value in config | Status |
|---|---|---|
| Device | `/dev/ttyUSB0` | assumes USB-serial probe |
| Baud | `9600` | **verify** |
| Protocol | `generic` | `hal/real/nmea_echo.py` implemented for NMEA DBT/DPT; exact sensor protocol **verify** |

**Open items**
- The exact echo-sounder model and its serial protocol are unknown. A NMEA
  DBT/DPT driver (`hal/real/nmea_echo.py`) is implemented as the likely
  interface, but the sentence set / baud must be confirmed on the actual probe
  (`TODO(HARDWARE VALIDATION)`).

## 4. Battery Monitor

| Parameter | Value in config | Status |
|---|---|---|
| I2C bus / addr | `1` / `0x40` | assumes a INA230/INA226 style shunt |
| Voltage min/max | `18.0` / `25.2` V | assumes 6S LiPo |
| Warn/Critical | `21.0` / `19.5` V | **do not derive by guessing** |
| Hysteresis | `0.5` V | prevents oscillation |
| Estop | hardware line | must be a real hard-wired break |

**Open items**
- Confirm the actual battery monitor part and I2C registers.
- The emergency-stop must be a **hard-wired relay/thruster-cut**, not software
  only. Software confirmation is not a substitute.

## 5. Camera (Raspberry Pi Camera Module 3)

- Uses `libcamera` / `picamera2` on the Pi. Simulated HAL returns a fake frame.
- Resolution `1280x720 @ 15 fps` is a config default; verify the camera
  supports it and that `record_directory` is on writable storage.

## 6. Compass

- The design includes an optional compass interface. **No compass part is
  specified.** A NMEA-compass driver (`hal/real/nmea_compass.py`) exists; if no
  magnetometer is fitted, the controller falls back to GNSS course over ground
  (`fix.course_deg`), which is invalid at low speed / stationary. A real
  magnetometer must be fitted for proper heading at rest.

## 7. Safety & Return-to-Home

- Pre-arm checks, GNSS-stale fail-safe, battery failsafe, echo-sounder timeout,
  and E-stop handling are implemented and **simulation-tested**. They are NOT a
  substitute for physical interlock testing.
- Return-to-home uses the acquired home position and is exercised in simulation
  (`test_fault_injection.py`, `test_full_mission_sim.py`).

## Summary — what blocks real-hardware use

1. Validate real GNSS driver (pyserial NMEA, `hal/real/nmea_gnss.py`).
2. Confirm the ESC control interface, then validate the real thruster driver
   (`hal/real/servo_pwm_thrusters.py`).
3. Confirm the echo-sounder protocol, then validate `hal/real/nmea_echo.py`.
4. Validate the real battery-monitor driver (`hal/real/ina226_battery.py`,
   smbus2 + correct registers).
5. Implement the E-stop as a hard-wired cut (software only is insufficient).
6. Bench-test PWM ranges and motor directions.
7. Field-tune PID gains (config defaults are simulation-safe only).
8. Acquire and field-validate a real home position.
9. Confirm GNSS heading vs. compass; fit and validate the magnetometer.