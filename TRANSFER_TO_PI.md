# Transfer to Raspberry Pi (Thonny)

The whole boat runs from one self-contained folder: **`pi/`**. It is built by
`scripts/make_pi_bundle.py` from the repository (the repo stays the single
source of truth; `pi/` is always a fresh copy):

```bash
python scripts/make_pi_bundle.py        # or: python scripts/make_pi_bundle.py -o boat
```

That produces one folder containing everything the Raspberry Pi needs and
nothing it does not:

```
pi/
├── main.py               # THE entry point (open this in Thonny)
├── conftest.py           # makes tests importable without packaging
├── pytest.ini            # pytest config (registers the hil marker)
├── requirements.txt      # dependency list
├── README.md             # quick-start reference
├── src/usv/              # the whole package (sim + real HAL drivers)
├── config/               # default.yaml + hardware.yaml (EDIT on the Pi)
├── scripts/              # run_survey.py, load_mission.py, setup_pi.sh
├── services/usv.service  # optional systemd unit template
├── missions/input/       # your survey boundary KMLs (put them here)
├── tests/                # the sim/test suite (runs on the Pi too)
└── docs/                 # on-boat reference (hardware, troubleshooting)
```

## Copy it to the Pi

```bash
# from the computer (SD card copy or ...):
scp -r pi pi@<pi-ip>:~/usv

# or simply copy the folder onto the SD card for Thonny
```

Then on the Pi console:

```bash
cd ~/usv
ls -R pi            # verify the layout arrived intact
```

## After copying

```bash
# 0) one-time bring-up (internet + sudo): UART/I2C, apt deps, pigpio daemon
sudo bash scripts/setup_pi.sh
sudo reboot

# 1) verify ports
ls -l /dev/ttyAMA0            # DGPS/GNSS
i2cdetect -y 1                # battery monitor (should list 0x40)
python3 -c "import pigpio; pi=pigpio.pi(); print('pigpio OK', pi.connected)"

# 2) first on-device run (READBACK ONLY — never commands thrust)
python3 main.py --no-simulate --hardware-test

# 3) full mission test with your KML against the REAL drivers
python3 scripts/run_survey.py missions/input/survey.kml --no-simulate
```

> Thonny: open `~/usv/main.py` and press Run. The mission core is
> identical whether run from Thonny, `python3 main.py`, or `scripts/run_survey.py`.

`python3 main.py --no-simulate --hardware-test` exercises every real driver
(GNSS/DGPS fix, INA226 battery voltage/current, echo sounder, E-stop reading,
camera health). It reports PASS/FAIL per subsystem and **never** commands
thrust. Run it before any mission that moves the boat.

## Verify on the Pi (optional but recommended)

```bash
cd ~/usv/pi
pip install -r requirements.txt
python -m pytest -q                      # simulated-only suite, hardware-safe
python3 scripts/run_survey.py missions/input/sample_survey.kml   # full sim e2e
```

## Your real-hardware checklist (before first thrust/water)

Edit `config/hardware.yaml` on the Pi with bench-measured values:

| Item | Config key | What to verify on the bench |
|------|-----------|------------------------------|
| ESCs (50A bidirectional) | `thrusters.{min,neutral,max}_pulse_us` | Measure pulse endpoints with an oscilloscope/servo tester; typical 1100/1500/1900 us @ 50 Hz |
| ESC wiring/gpio | `thrusters.left_esc_output`, `right_esc_output` | Confirm BCM GPIO numbers match the actual wiring |
| Motor direction | `thrusters.motor_invert_left/right` | Set so positive thrust = forward on both motors |
| Thrusters (T60) | (no key — physical) | Confirm mounting and prop direction; never run motors dry |
| DGPS/GNSS | `gnss.port`, `gnss.baud`, `gnss.min_fix_quality` | `fix_quality: 2` (DGPS) passes because `min_fix_quality: 1` |
| Heading source | `gnss.heading_valid`, `compass.*` | Defaults to GNSS course-over-ground; fit & enable a compass for accurate heading at standstill |
| Battery shunt | `battery.shunt_resistance_ohm` | MUST match the physical INA226 shunt (0.002 recommended) |

PID gains (`control.heading_k*`, `control.speed_k*`, `control.max_*`) are
water-tuning values — the sign conventions and anti-windup logic are
unit/integration-tested, but start conservative and nudge on the water.