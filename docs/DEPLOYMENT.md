# Deployment Guide

This guide takes a fresh Raspberry Pi to a running two-Pi system. Commands are
written for Raspberry Pi OS (Bookworm or later). Run them on the Pi named in
each section.

---

## 1. What you need

| Item | Notes |
|------|-------|
| Boat Pi | Raspberry Pi 4/5, 4 GB+ recommended |
| Screen Pi | Raspberry Pi 4/5 with 7–10" touchscreen |
| Storage | 32 GB+ A2 microSD each |
| Network | Wi-Fi router, direct Wi-Fi, or two HaLow modules |
| GNSS | u-blox F9P-class receiver on the boat UART |
| ESCs/thrusters | 2× 50 A bidirectional ESC, 2× T60 860 KV |
| Battery monitor | INA226 on I²C |

Default addressing used throughout:

| Device | Reachable as |
|--------|--------------|
| Screen Pi | `usv-screen.local` |
| Boat Pi | `usv-boat.local` |

The shipped configs use `auto`, so each Pi learns the other's DHCP address at
runtime. The literal addresses in the copy/SSH examples below are only the
initial bootstrap; after `install_service.sh` / `install_autostart.sh` you can
use the `.local` names.

---

## 2. Flash and prepare both Pis

1. Flash Raspberry Pi OS with the desktop (screen Pi) or Lite (boat Pi).
2. Enable SSH and configure Wi-Fi in the imager if available.
3. Boot, update, and set a unique hostname:

```bash
sudo raspi-config          # System Options → Hostname
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

4. Confirm time sync. Command timestamps and mission logs assume a sane clock:

```bash
timedatectl
```

---

## 3. Copy the software

From the development machine:

```bash
scp -r boat_pi   pi@192.168.50.20:/home/pi/usv/
scp -r screen_pi pi@192.168.50.10:/home/pi/usv/
```

Or use the helper:

```bash
bash boat_pi/scripts/deploy.sh \
  --boat=pi@192.168.50.20 --screen=pi@192.168.50.10
```

Add `--skip-deps` if the system packages are already installed. Add `--halow`
only after the HaLow interfaces exist and are addressed.

---

## 4. Boat Pi

### 4.1 System bring-up

```bash
ssh pi@192.168.50.20
cd /home/pi/usv/boat_pi
sudo bash scripts/setup_pi.sh
sudo reboot
```

The script enables the hardware UART and I²C, installs runtime packages, and
adds the user to `gpio`, `i2c`, `spi`, `video` and `dialout`.

After reboot:

```bash
cd /home/pi/usv/boat_pi
python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

`--system-site-packages` is required so the apt-installed hardware libraries
(`picamera2`, `lgpio`) remain importable inside the venv. `smbus2` is normally
provided by `python3-smbus2`; if your image does not have it, the pip install
in `requirements.txt` supplies it. Do not pip-upgrade Pillow: apt's
`python3-pil` + `python3-pil.imagetk` are the matched pair the GUI needs.

### 4.2 Verify devices

```bash
ls -l /dev/ttyAMA0            # GNSS
i2cdetect -y 1                # INA226 at 0x40
python -c "import lgpio; h=lgpio.gpiochip_open(0); print('lgpio OK', h)"
```

### 4.3 Configure hardware

Edit `config/hardware.yaml` with the values measured on your build. At a
minimum:

- ESC GPIO pins (default BCM 12 and 13)
- ESC pulse endpoints and neutral
- motor invert flags
- GNSS port/baud
- battery shunt
- compass settings

See [`HARDWARE_SETUP.md`](HARDWARE_SETUP.md).

### 4.4 Configure the link

Edit `config/link.yaml`:

```yaml
link:
  enabled: true
  boat_bind_ip: 0.0.0.0
  ground_host: auto              # learn the screen Pi from its first packet
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560
  telemetry_rate_hz: 5.0
  heartbeat_timeout_s: 2.0
  link_loss_timeout_s: 6.0
  loss_action: safe_hold
  require_link_before_arm: true
  inbound_dir: ./missions/inbound

  # Attended manual control limits
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_ramp_rate_pct_per_s: 120.0
  manual_command_timeout_s: 1.0
```

`ground_host: auto` replies to whichever ground station last sent a valid
packet. A literal IPv4 address or `usv-screen.local` also works.

### 4.5 Self-test

```bash
python main.py --no-simulate --hardware-test --tolerant-hardware
```

This is readback-only. It never commands thrust. Resolve every FAIL before
connecting the ESCs to the thrusters.

---

## 5. Screen Pi

### 5.1 System bring-up

```bash
ssh pi@192.168.50.10
cd /home/pi/usv/screen_pi
sudo bash scripts/setup_pi.sh
sudo reboot
```

The script installs Tk, Pillow, YAML and RPi.GPIO, checks for 802.11ah
capability, creates runtime directories, and writes a default ground-station
config without overwriting an existing one.

Install the no-terminal launcher, then reboot:

```bash
sudo bash scripts/install_autostart.sh
sudo reboot
```

`install_autostart.sh` sets the hostname to `usv-screen`, enables avahi and
NetworkManager, enables **desktop auto-login**, creates the runtime directories,
and adds the kiosk autostart entry plus the **USV Kiosk** / **USV Wi-Fi Setup**
desktop shortcuts. After the reboot the kiosk opens by itself with no keyboard
or terminal, and either shortcut starts the console or the Wi-Fi window by hand.

### 5.2 Configure the boat address and ports

The default config needs no address edit:

```yaml
ground_station:
  boat_host: "auto"              # discover the boat from its first packet
  bind_ip: "0.0.0.0"
  telemetry_port: 14550
  command_port: 14551
  file_port: 14552
  video_port: 14560
  critical_commands: "ABORT,HOLD,RETURN_HOME,PAUSE,MANUAL,AUTO"
  manual_max_throttle_pct: 60.0
  manual_max_steering_pct: 60.0
  manual_send_hz: 10.0
```

`MANUAL_CONTROL` is deliberately not in `critical_commands`: a stale throttle
setpoint must never be retransmitted.

### 5.3 Configure the kiosk

Edit `config/screen.yaml`:

- `gpio_buttons` if physical buttons are fitted
- `arm_hold_ms: 1500`, `arm_countdown_s: 3`
- `link_budget_kbps` for your radio
- display: `fullscreen: false` by default (windowed with taskbar for Wi-Fi/setup access); set `true` for dedicated kiosk
- health thresholds and watchdog settings

### 5.4 Validate and test

```bash
python main.py --dry-run
python main.py --headless --duration 30
```

With the boat powered on (its service starts `--remote --headless`
automatically), the headless console should show `LINK UP` and boat telemetry.
Then start the windowed kiosk:

```bash
python main.py
```

---

## 6. Network configuration

### 6.1 Ordinary Wi-Fi

Both Pis must be on the same subnet and able to reach each other. You do not
need their IP addresses; mDNS and automatic discovery handle it:

```bash
ping usv-boat.local       # from the screen
ping usv-screen.local     # from the boat
```

The shipped configs use `ground_host: auto` / `boat_host: "auto"`, so each end
learns the other's DHCP address from the first valid packet. Ensure the router
or firewall does not block UDP 14550/14551/14560 or TCP 14552 between hosts.

To join Wi-Fi without a terminal, tap **WI-FI SETUP** in the kiosk mission bar,
open **USV Wi-Fi Setup** on the desktop, or run
`python3 scripts/wifi_setup.py`. It uses NetworkManager and shows the
addresses and mDNS name once connected.

### 6.2 Static addressing (optional)

Automatic discovery is the default. If you specifically want a fixed address,
use DHCP reservations on the router or configure it with NetworkManager:

```bash
sudo nmcli con mod "preconfigured" \
  ipv4.addresses 192.168.50.20/24 \
  ipv4.method manual
sudo nmcli con up "preconfigured"
```

Then set `ground_host` / `boat_host` to that address instead of `auto`.

### 6.3 Wi-Fi HaLow (802.11ah)

1. Fit a HaLow module (e.g. Morse Micro MM6108 or Newracom NRC7292) on each Pi.
2. Confirm the interface and capabilities:

```bash
ip link
iw dev
iw phy | grep -iE 'halow|802.11ah'
```

3. Configure both radios on the same SSID/channel. Example boat overlay in
   `config/wifi_halow.yaml`:

```yaml
wifi_halow:
  enabled: true
  interface: "wlan1"
  ssid: "USV-HALOW"
  password: "change-this-password"   # the field is `password`, not `psk`
  country_code: "US"
  channel: 1
  bandwidth_mhz: 1

link:
  enabled: true
  # Auto-discovery also works on HaLow; pin the address only if you prefer.
  ground_host: "192.168.50.10"       # screen Pi; or leave `auto`
  boat_bind_ip: "0.0.0.0"            # this boat; bind all interfaces
  telemetry_rate_hz: 2.0
  link_loss_timeout_s: 10.0
  loss_action: safe_hold
```

4. Match the screen side:

```yaml
ground_station:
  halow_mode: true
  boat_host_halow: "192.168.50.20"
  bind_ip_halow: "0.0.0.0"
  video_max_fps_halow: 3.0
  video_requested_quality_halow: 40
  video_requested_width_halow: 320
```

5. Reduce video load: 3 fps, 320 px wide, quality ≈40.
6. Run the progressive range test in [`RANGE_TEST.md`](RANGE_TEST.md).

The application protocol and ports are identical; only the interface,
addresses and timing/budget values change.

---

## 7. Auto-start without a terminal

Both Pis install their launcher once and then start by themselves on every
boot. Neither needs a monitor or an SSH session.

### 7.1 Boat

```bash
cd /home/pi/usv/boat_pi
sudo bash scripts/install_service.sh
journalctl -u usv-boat -f
```

The installer sets the hostname to `usv-boat`, enables avahi and installs
`usv-boat.service`, which runs `scripts/start_boat.sh --remote --headless`
with `Restart=always`. The wrapper detects a non-Pi host and falls back to
simulation.

### 7.2 Screen

```bash
cd /home/pi/usv/screen_pi
sudo bash scripts/install_autostart.sh
```

This sets the hostname to `usv-screen`, enables avahi, enables desktop
auto-login, creates `/var/lib/usv-screen` and `/var/log/usv-screen`, adds the
**USV Wi-Fi Setup** desktop shortcut, and installs an XDG autostart entry that
opens the kiosk when the desktop session starts. That is more reliable than a
system service because `DISPLAY` belongs to the desktop session.

Optional, for a headless image with no desktop session:

```bash
sudo cp /home/pi/usv/screen_pi/services/usv-screen.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now usv-screen
journalctl -u usv-screen -f
```

The service runs at `graphical.target` and uses `DISPLAY=:0`. If no display is
present, `scripts/start_screen.sh` switches to `--headless`.

### 7.3 Useful service commands

```bash
sudo systemctl status usv-boat
sudo systemctl restart usv-boat
sudo systemctl stop usv-boat
journalctl -u usv-boat --since "10 min ago"
```

---

## 8. Updating the software

```bash
# Stop the service first
sudo systemctl stop usv-boat

# Replace the folder from the development machine, or git pull
scp -r boat_pi pi@192.168.50.20:/home/pi/usv/

# Re-check protocol parity if the wire protocol changed
python screen_pi/sync_protocol.py --check

sudo systemctl start usv-boat
```

Keep `boat_pi/src/usv/link/protocol.py` and
`screen_pi/gslink/protocol.py` byte-identical. `sync_protocol.py --check`
enforces this.

---

## 9. Deployment checklist

- [ ] Both Pis boot with a correct clock and network.
- [ ] Boat `--hardware-test` passes (or only optional items are skipped).
- [ ] Screen `--dry-run` passes and the link budget is `OK`.
- [ ] Screen sees `LINK UP` and fresh telemetry from the boat.
- [ ] Video works, or is intentionally disabled.
- [ ] Services are enabled and survive a reboot.
- [ ] Hardware, safety and water-trial checklists in
      [`HARDWARE_SETUP.md`](HARDWARE_SETUP.md) and [`SAFETY.md`](SAFETY.md)
      are complete.
