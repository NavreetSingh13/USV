# Transfer to the Raspberry Pis

This project deploys as **two independent folders**:

- `boat_pi/` → the Raspberry Pi on the boat (vehicle computer)
- `screen_pi/` → the Raspberry Pi with the operator touchscreen (ground station)

There is no `pi/` bundle and no `scripts/make_pi_bundle.py` any more. Each
folder is self-contained and is started with its own `main.py`.

For full wiring, service installation and network details see
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and
[`docs/HARDWARE_SETUP.md`](docs/HARDWARE_SETUP.md).

---

## 1. Copy the folders

From the development machine:

```bash
# Boat Pi
scp -r boat_pi   pi@<boat-pi-ip>:/home/pi/usv/

# Screen Pi
scp -r screen_pi pi@<screen-pi-ip>:/home/pi/usv/
```

Or copy the two folders onto the SD cards and open `main.py` in Thonny.

The resulting layout on each Pi is:

```text
/home/pi/usv/
├── boat_pi/          # on the boat Pi
│   ├── main.py
│   ├── config/
│   ├── src/usv/
│   ├── missions/
│   ├── scripts/
│   ├── services/
│   └── tests/
└── screen_pi/        # on the operator Pi
    ├── main.py
    ├── config/
    ├── gs/  gslink/  kiosk/
    ├── scripts/
    ├── services/
    └── tests/
```

You can also deploy both with the helper script from the repository root:

```bash
bash boat_pi/scripts/deploy.sh \
  --boat=pi@<boat-pi-ip> --screen=pi@<screen-pi-ip>
```

Add `--halow` only after the HaLow interfaces are configured, and
`--skip-deps` when the system packages are already installed.

---

## 2. Boat Pi — first boot

```bash
ssh pi@<boat-pi-ip>
cd /home/pi/usv/boat_pi
sudo bash scripts/setup_pi.sh
sudo reboot
```

After reboot:

```bash
cd /home/pi/usv/boat_pi
python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# Verify ports and buses
ls -l /dev/ttyAMA0                 # GNSS / DGPS UART
i2cdetect -y 1                     # INA226 should appear at 0x40
python -c "import lgpio; h=lgpio.gpiochip_open(0); print('lgpio OK', h)"
```

`--system-site-packages` keeps the apt-installed hardware libraries visible
from inside the venv.

Edit `config/hardware.yaml` with the values measured on **your** boat:

- ESC outputs: left BCM GPIO 12 (physical pin 32), right BCM GPIO 13 (pin 33)
- ESC pulses: 1000 / 1500 / 2000 µs at 50 Hz
- Motor invert flags (verify direction with the propellers removed)
- GNSS port/baud
- INA226 shunt resistance
- Compass settings, if fitted

Run the readback-only self-test. It never commands thrust:

```bash
python main.py --no-simulate --hardware-test --tolerant-hardware
```

`PASS` means the driver and readback path work. It is **not** a thrust test.

---

## 3. Screen Pi — first boot

```bash
ssh pi@<screen-pi-ip>
cd /home/pi/usv/screen_pi
sudo bash scripts/setup_pi.sh
sudo reboot
```

After reboot:

```bash
cd /home/pi/usv/screen_pi
sudo bash scripts/install_autostart.sh
sudo reboot
```

The shipped `config/ground_station.yaml` already uses `boat_host: "auto"`, so
no address edit is needed. The two Pis discover each other from the first valid
packet. They are reachable as:

| Device | Reachable as |
|--------|--------------|
| Screen Pi | `usv-screen.local` |
| Boat Pi | `usv-boat.local` |

`install_autostart.sh` also adds the **USV Wi-Fi Setup** desktop shortcut, so
the screen Pi can join Wi-Fi without a terminal. All four ports must match the
boat's `config/link.yaml`: UDP 14550 telemetry, UDP 14551 commands, TCP 14552
files, UDP 14560 video.

Validate without starting the threads:

```bash
python main.py --dry-run
```

Then run a short headless link check with the boat powered on:

```bash
python main.py --headless --duration 30
```

---

## 4. Start the real system

Use two terminals during commissioning.

```bash
# Boat Pi — ground-station mode: stream telemetry/video and wait for commands
cd /home/pi/usv/boat_pi
python main.py --no-simulate --remote

# Screen Pi — touchscreen kiosk
cd /home/pi/usv/screen_pi
python main.py
```

Or install auto-start once and let both Pis come up on their own:

```bash
# Boat — systemd service, hostname usv-boat, remote + headless
cd /home/pi/usv/boat_pi
sudo bash scripts/install_service.sh

# Screen — desktop kiosk autostart, hostname usv-screen, Wi-Fi shortcut
cd /home/pi/usv/screen_pi
sudo bash scripts/install_autostart.sh
```

If the boat is not already running in `--remote` mode, the screen will show a
down link. That is expected; start the boat process first, then the screen.

---

## 5. Local workflow without a screen Pi

The boat can also run the complete workflow by itself. This is useful on the
bench and for single-process tests:

```bash
cd /home/pi/usv/boat_pi

# Simulated full mission
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml --max-steps 80000

# Real hardware, boundary chosen on the boat display or via CLI
python main.py --no-simulate --boundary missions/input/survey.kml
```

Phases printed by `main.py`:

```text
PHASE 1/6  startup + camera
PHASE 2/6  survey boundary KML
PHASE 3/6  home acquisition
PHASE 4/6  lawnmower planning
PHASE 5/6  pre-arm checks + arm
PHASE 6/6  mission execution + logging
```

---

## 6. Verify on the Pis (optional)

The automated suite is simulation-only and safe on hardware.

```bash
# Boat
cd /home/pi/usv/boat_pi
python -m pytest -q

# Screen
cd /home/pi/usv/screen_pi
python -m pytest -q

# From the repository root: protocol copies must be identical
python screen_pi/sync_protocol.py --check
```

---

## 7. Before the first water trial

- [ ] Propellers removed for all bench tests, especially direction checks.
- [ ] ESC pulse endpoints measured and `hardware.yaml` updated.
- [ ] Motor directions verified; positive thrust means forward on both sides.
- [ ] Drive-power cut tested under load and reachable from the helm.
- [ ] GNSS fix quality and satellite count verified outdoors.
- [ ] Battery voltage/current readings compared with a multimeter.
- [ ] Link `UP` on the screen, with a sane latency and link budget.
- [ ] ARM hold + countdown tested with thrusters disconnected.
- [ ] PAUSE, HOLD, RETURN_HOME and ABORT each tested at low speed.
- [ ] Failsafe tested by powering off the screen Pi (boat must enter safe hold).
- [ ] Mission run in an attended area with a recovery boat.

Hardware-in-the-loop and on-water validation are intentionally **not** claimed
by the automated suite; they must be performed on the physical build.
