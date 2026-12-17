# Hardware Setup and Bench Bring-Up

This document covers the physical build and the checks that must pass before
the boat is allowed to move under its own power. It does **not** replace the
manufacturer documentation for the ESCs, thrusters, GNSS receiver or battery
monitor.

> **Safety:** remove the propellers for every bench test. Keep the boat
> restrained and be ready to cut drive power at the battery/master switch. The
> automated hardware self-test only reads sensors; it never commands thrust.

---

## 1. Boat Pi wiring

### 1.1 Thrusters and ESCs

| Signal | Boat Pi | Physical header pin | Wire colour (as built) |
|--------|---------|---------------------|------------------------|
| Left ESC signal | BCM GPIO 12 | Pin 32 | White |
| Right ESC signal | BCM GPIO 13 | Pin 33 | Black |
| ESC ground | GND | Pins 30 and 34 | Brown |

- 2× T60 860 KV thrusters, one CW and one CCW.
- 2× 50 A bidirectional ESCs.
- PWM: 50 Hz, 1000 µs reverse, 1500 µs neutral, 2000 µs forward.
- **Both ESCs must see neutral at power-on.** Power the ESCs only after the Pi
  has booted and the PWM backend has initialised neutral.
- Keep ESC signal wires away from the radio and antenna feed.

The defaults live in `boat_pi/config/hardware.yaml`:

```yaml
thrusters:
  left_esc_output: 12
  right_esc_output: 13
  pwm_frequency_hz: 50
  min_pulse_us: 1000
  neutral_pulse_us: 1500
  max_pulse_us: 2000
  motor_invert_left: false
  motor_invert_right: false
  pwm_backend: lgpio
```

### 1.2 GNSS / DGPS

| Item | Default |
|------|---------|
| Receiver | u-blox F9P-class, RTK capable |
| Port | `/dev/ttyAMA0` |
| Baud | 115200 |
| Minimum fix quality | 1 (GPS) |
| Minimum satellites | 6 |
| Maximum HDOP | 2.5 |

**Wiring (Boat Pi UART):**

| GPS wire | Raspberry Pi |
|----------|--------------|
| VCC | Pin 2 (5V) |
| RX | Pin 8 (GPIO14/TXD) |
| TX | Pin 10 (GPIO15/RXD) |
| GND | Pin 6 (GND) |

On startup, `boat_pi/main.py` logs the configured GPS port/baud, wiring note,
and whether a qualified fix or NMEA stream is present. Autonomous arming still
waits for an accurate home fix via `acquire_home()`.

DGPS/RTK corrections are optional and configured in `config/dgps.yaml`:

```yaml
dgps:
  enabled: false
  port: "/dev/ttyAMA1"
  baud: 115200
  min_fix_quality: 2
```

When DGPS is not configured or not connected, the workflow continues on
standard GNSS and DGPS-specific checks are skipped.

Verify the receiver without the application:

```bash
sudo apt install -y gpsd-clients
gpsmon /dev/ttyAMA0
# or
cat /dev/ttyAMA0 | head -50
```

You should see NMEA sentences such as `$GNGGA` and `$GNRMC`.

### 1.3 Battery monitor

| Item | Default |
|------|---------|
| Device | INA226-compatible |
| Bus | I²C bus 1 |
| Address | `0x40` |
| Shunt | `0.002 Ω` |

```bash
sudo apt install -y i2c-tools
i2cdetect -y 1
```

The shunt value in `config/hardware.yaml` **must** match the physical resistor.
Compare the reported voltage with a multimeter before the first mission.

### 1.4 Compass (optional)

If fitted, enable it in `config/hardware.yaml`:

```yaml
compass:
  enabled: true
  port: /dev/ttyUSB1
  baud: 4800
  protocol: nmea_hdt
```

With the compass disabled, heading falls back to GNSS course over ground. That
fallback is invalid when the boat is stationary.

### 1.5 Camera (optional)

A Pi Camera Module 3/HQ on CSI is supported through Picamera2. The mission
continues without it: camera health is reported, video is absent, and all
navigation/safety functions remain available.

---

## 2. Screen Pi wiring

| Item | Notes |
|------|-------|
| Touchscreen | DSI or HDMI, 800×480 minimum |
| Buttons (optional) | Active-low momentary buttons to GND on BCM GPIO |
| Pull-ups | Internal pull-ups (`button_pullup: true`) |
| Radio | Same Wi-Fi/HaLow network as the boat |

Example `screen_pi/config/screen.yaml`:

```yaml
screen:
  gpio_buttons: "ABORT=27,HOLD=22,RETURN_HOME=23,PAUSE=24,START=25"
  button_debounce_ms: 40
  button_pullup: true
  safety_hold_ms: 1200
  abort_immediate: true
```

- `ABORT` acts immediately.
- `HOLD`, `RETURN_HOME`, `PAUSE`, `RESUME` and `START` require a sustained
  press.
- A disconnected button reads as “not pressed”, so a broken wire cannot
  fabricate an abort.

---

## 3. Power and grounding

- Use a common ground for the Pi, ESCs, sensors and radio.
- Power the Pi from a regulated 5 V supply, not the ESC BEC alone.
- Keep the radio antenna clear of the ESCs and power cabling.
- Fit a fuse on the main battery feed.
- Confirm the battery voltage range configured in `hardware.yaml` matches the
  pack (default warning 21.0 V, critical 19.5 V for a 6S pack).

---

## 4. ESC calibration and direction check

> Perform this section with **propellers removed** and the boat restrained.

1. Power the Pi and let the application initialise neutral PWM.
2. Confirm both ESCs arm with no motion.
3. Use a servo tester or the application's bench test to apply a small forward
   command and observe the motor direction.
4. Set `motor_invert_left` / `motor_invert_right` so **positive thrust means
   forward on both sides**.
5. Measure or confirm the pulse endpoints. If the ESC documentation differs
   from 1000/1500/2000 µs, update `min_pulse_us`, `neutral_pulse_us` and
   `max_pulse_us`.
6. Re-test neutral, small forward and small reverse.
7. Only then fit the propellers and repeat at low power in water.

If the boat turns instead of going straight at equal commands, re-check motor
direction and the differential mixing configuration before changing PID gains.

---

## 5. Bench bring-up sequence

Run these in order on the boat Pi:

```bash
cd /home/pi/usv/boat_pi
source venv/bin/activate

# 1. Ports and permissions
ls -l /dev/ttyAMA0
i2cdetect -y 1

# 2. Simulated end-to-end workflow (no hardware commands)
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml --max-steps 80000

# 3. Readback-only hardware self-test — NEVER commands thrust
python main.py --no-simulate --hardware-test --tolerant-hardware

# 4. Link check with the screen Pi powered on
python main.py --no-simulate --remote
```

The self-test prints a PASS/FAIL line per subsystem:

| Subsystem | What PASS means |
|-----------|-----------------|
| GNSS | Driver healthy and a fix record can be read |
| Battery | INA226 readable, voltage > 0 |
| Compass | Healthy and heading readable (or reported as not fitted) |
| Thrusters | Health check only; **no motion command is sent** |
| Camera | Frame capture works (or reported unhealthy) |

`--tolerant-hardware` allows a missing non-critical sensor during bench
bring-up. Do not use it to hide a failure on a flight-critical sensor.

---

## 6. Pre-water checklist

- [ ] Propellers fitted only after all direction checks.
- [ ] ESC neutral at power-on verified.
- [ ] Both motors produce forward thrust with positive commands.
- [ ] GNSS fix outdoors: ≥6 satellites, HDOP ≤2.5.
- [ ] DGPS fix quality ≥2 if DGPS is enabled.
- [ ] Battery voltage/current agree with a multimeter.
- [ ] Camera video reaches the screen Pi (if fitted).
- [ ] Screen shows `LINK UP`; link budget is `OK`.
- [ ] ARM hold + 3 s countdown works with thrusters disconnected.
- [ ] PAUSE, HOLD, RETURN_HOME and ABORT tested at low speed.
- [ ] Powering off the screen causes the boat to enter its configured
      `loss_action` within the timeout.
- [ ] Recovery plan, rescue boat and observer are in place.

Hardware-in-the-loop testing and an attended water trial remain mandatory even
when every automated test passes.
