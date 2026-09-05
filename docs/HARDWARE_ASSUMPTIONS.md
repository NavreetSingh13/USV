# Hardware Assumptions (MUST be verified)

This document records **every assumption** the software makes about the physical
build. **None of these have been tested on real hardware.** The software ships
with a simulated HAL (`usv.hal.simulated`) and runs correctly in simulation.
Before any first-water or first-power use, every item below must be verified
and the real HAL drivers implemented as the Protocols in `usv.hal.interfaces`.

> ⚠️ Nothing in this stack has been exercised on the physical Raspberry Pi 5
> build. Any claim of "commercial-ready" is invalid until the items below are
> validated on the actual hardware and the real drivers are implemented.

> Current status: see [`FINAL_ENGINEERING_VERIFICATION_REPORT.md`](FINAL_ENGINEERING_VERIFICATION_REPORT.md)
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
- Real driver not implemented (`TODO(HARDWARE VALIDATION)`).

## 3. Echo Sounder

| Parameter | Value in config | Status |
|---|---|---|
| Device | `/dev/ttyUSB0` | assumes USB-serial probe |
| Baud | `9600` | **verify** |
| Protocol | `generic` | **no concrete protocol implemented** |

**Open items**
- The exact echo-sounder model and its serial protocol are unknown. The stack
  has a `generic` placeholder only. A protocol-specific driver must be written
  once the sensor is known (`TODO(HARDWARE VALIDATION)`).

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
  specified.** If none is fitted, the controller falls back to GNSS course over
  ground (`fix.course_deg`), which is invalid at low speed / stationary. A real
  magnetometer (e.g. QMC5883L/BMP388 combo) must be added for proper heading.

## 7. Safety & Return-to-Home

- Pre-arm checks, GNSS-stale fail-safe, battery failsafe, echo-sounder timeout,
  and E-stop handling are implemented and **simulation-tested**. They are NOT a
  substitute for physical interlock testing.
- Return-to-home uses the acquired home position and is exercised in simulation
  (`test_fault_injection.py`, `test_full_mission_sim.py`).

## Summary — what blocks real-hardware use

1. Implement real GNSS (pyserial NMEA) driver.
2. Implement real ESC/thruster driver after confirming ESC control interface.
3. Implement real echo-sounder driver after confirming the sensor protocol.
4. Implement real battery-monitor driver (smbus2 + correct registers).
5. Implement real E-stop as a hard-wired cut (software only is insufficient).
6. Bench-test PWM ranges and motor directions.
7. Field-tune PID gains (config defaults are simulation-safe only).
8. Acquire and field-validate a real home position.
9. Confirm GNSS heading vs. compass; add a magnetometer if needed.