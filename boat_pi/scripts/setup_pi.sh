#!/usr/bin/env bash
# Raspberry Pi bring-up for the USV stack.
#
# Run on the boat's Pi (Raspberry Pi OS Bookworm or later):
#     sudo bash scripts/setup_pi.sh
#
# What it does:
#   1. Enables the hardware UART (GNSS) and the I2C bus (battery monitor).
#   2. Installs every runtime dependency via apt (avoids pip/PEP 668 issues
#      on Raspberry Pi OS: pyyaml, pyproj, shapely, pyserial, smbus2,
#      lgpio, picamera2) plus the on-screen GUI stack (python3-tk, Pillow).
#   3. Grants the current user access to the gpio/i2c/spi groups (the default
#      lgpio backend drives gpiochip0 directly — no pigpio daemon required).
#   4. Adds the current user to the video/dialout groups.
#
# After it finishes: reboot, then verify with
#     ls -l /dev/ttyAMA0
#     i2cdetect -y 1
#     python3 -c "import lgpio; h=lgpio.gpiochip_open(0); print('lgpio OK', h)"
#
# Then run the stack (main.py is the only entry point):
#     python3 main.py --no-simulate --hardware-test --tolerant-hardware
#     python3 main.py --no-simulate --remote          # ground-station mode
#     python3 main.py --no-simulate --headless \
#         --boundary missions/input/survey.kml --line-spacing 5
set -euo pipefail

echo "==> Enabling the hardware serial port (no login console) and I2C"
raspi-config nonint do_serial 2 || true   # 2 = UART enabled, login console off
raspi-config nonint do_i2c 0 || true      # 0 = I2C enabled

echo "==> Installing system + Python runtime packages"
apt-get update
apt-get install -y \
  python3 \
  python3-pip \
  python3-yaml \
  python3-pyproj \
  python3-shapely \
  python3-serial \
  python3-lgpio \
  python3-picamera2 \
  python3-pil \
  python3-pil.imagetk \
  python3-tk \
  i2c-tools

# smbus2 is what usv.hal.ports imports. Bookworm packages it separately from
# python3-smbus; if the apt name is unavailable, the pip install in
# requirements.txt provides it. Do not let a missing optional package abort
# the whole bring-up.
apt-get install -y python3-smbus2 \
  || echo "==> python3-smbus2 not available via apt; pip will install smbus2"

echo "==> Granting gpio, i2c, spi, camera (video) and serial (dialout) access to $USER"
usermod -a -G gpio,i2c,spi,video,dialout "$USER" || true

echo "==> lgpio drives gpiochip0 directly — no pigpio daemon is required"

echo
echo "Done. Reboot now so UART/I2C/group changes take effect:"
echo "    sudo reboot"
echo
echo "Post-boot verifications:"
echo "    ls -l /dev/ttyAMA0"
echo "    i2cdetect -y 1"
echo "    python3 -c \"import lgpio; h=lgpio.gpiochip_open(0); print('lgpio OK', h)\""