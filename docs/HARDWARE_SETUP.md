# Hardware Setup (information / target — not yet executed)

> **This is a target wiring/integration guide, not a record of completed
> work.** The real HAL drivers are implemented and unit-tested
> (`src/usv/hal/real/`), but **physical wiring, bench tests, HIL, and water
> tests have NOT been performed**. Every parameter here is an assumption
> pending on-boat verification. The authoritative source of unknown values is
> `HARDWARE_ASSUMPTIONS.md`; code markers are `TODO(HARDWARE_VALIDATION)`.

## 1. Bill of materials (per the project brief)

| Item | Interface (assumed) | Status |
|---|---|---|
| Raspberry Pi 5 | — | on hand |
| RadioLink M10N (SE100) GNSS | UART, tentatively `/dev/ttyAMA0` @ 115200 | **baud/protocol unverified** |
| 2× 50 A bidirectional ESC | PWM/servo? (control scheme **unknown**) | **must confirm** |
| 2× 860 KV T60 thrusters (CW/CCW) | direction per ESC channel | **verify on bench** |
| Camera (Pi Camera 3 / generic) | CSI / USB | unverified |
| Touchscreen | HDMI/DSI | unverified |
| Echo sounder | serial, tentatively `/dev/ttyUSB0` @ 9600 | **protocol unknown** |
| Battery monitor | I2C, tentatively bus 1 addr 0x40 (INA230/226-style) | **part/registers unknown** |
| Emergency stop | hard-wired pwr cut | **not wired** |
| Optional compass | I2C/SPI | **no part specified** |

Nothing in the BOM table above claims to describe measured behaviour.

## 2. Raspberry Pi prep (target commands)

```bash
sudo raspi-config   # Enable UART + I2C, then reboot
ls /dev/tty*        # expect ttyAMA0 for GNSS UART
i2cdetect -y 1      # expect the battery monitor address
```

## 3. Serial / I2C discipline (must-before-connect)

- **One reader per device.** Only the control loop consumes GNSS/compass;
  UI/telemetry use executor snapshots. The code enforces this; real drivers
  must too (two threads reading a serial port corrupts the stream).
- Ensure 3.3 V-logic compatibility on every UART tap; the M10N is often 3.3 V
  TTL — never power it from the 5 V rail.
- Verify each serial device with a terminal at its baud **before** configuring
  it in `hardware.yaml`.

## 4. ESC / thruster bring-up (MANDATORY bench sequence)

1. Confirm the ESC's control interface (PWM pulse, or analog, or S.Bus-like).
   Do **not** assume the `1100/1500/1900 µs` defaults.
2. With the props OFF, verify neutral: both channels at `neutral_pulse_us`.
3. Verify CW/CCW direction mapping and config `motor_invert_*` accordingly.
4. Verify ramp behaviour and that `set_thrust` clamps correctly.
5. Only then fit props, still on the bench, with the physical E-stop armed.

## 5. Safety wiring (must precede any powered thruster activity)

- Install a hard-wired emergency-stop that cuts thruster power
  independently of software. Software check is NOT a substitute (SAFETY.md §4).

## 6. GNSS homework

- Determine actual NMEA sentences emitted (GGA/RMC/VTG?) and at what baud.
- Record typical fix quality, sat count, HDOP at your site.
- If RTK/base correction is intended, document the correction source on the
  M10N; the config model already supports `fix_quality` scales (1/2/4/5).

## 7. Echo sounder homework

- Identify the exact model; extract its serial protocol. The stack's
  `EchoSounderConfig.protocol: "generic"` is a placeholder — a real driver
  cannot be written until the protocol is known.

## 8. Battery monitor homework

- Identify the exact INA2xx or equivalent part; confirm bus/address/registers.
- Measure the cell chemistry's real min/max voltage instead of assuming 6S
  values; set `BatteryConfig.voltage_min_v/max`, `warning`, `critical`.

## 9. When the values are confirmed on the boat

The real drivers (`src/usv/hal/real/`) already implement every HAL `Protocol`
in `hal/interfaces.py` (`GNSSInterface`, `ThrusterInterface`,
`EchoSounderInterface`, `BatteryMonitorInterface`, `CompassInterface`,
`EStopInterface`) and are wired into `Application._init_hardware` behind
`simulate=False`. After confirming each value above:

1. Update `config/hardware.yaml` (echo protocol, bauds, I2C address/shunt,
   pulse endpoints, E-stop pin/polarity).
2. Run `python3 main.py --no-simulate --hardware-test` (readbacks only).
3. Run the HIL smoke test (`USV_HIL=1 python3 -m pytest tests/hil/ -q`).
4. Bench-validate thruster direction/signing and PWM endpoints (props OFF)
   before any powered thruster test.