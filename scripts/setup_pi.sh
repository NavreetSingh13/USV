#!/usr/bin/env bash
# Raspberry Pi bring-up for the USV bathymetry stack.
#
# Run on the boat's Pi (Raspberry Pi OS Bookworm or later):
#     sudo bash scripts/setup_pi.sh
#
# What it does:
#   1. Enables the hardware UART (GNSS) and the I2C bus (battery monitor).
#   2. Installs every runtime dependency via apt (avoids pip/PEP 668 issues
#      on Raspberry Pi OS: pyyaml, pyproj, shapely, pyserial, smbus2,
#      pigpio, picamera2) plus the on-screen GUI stack (python3-tk, Pillow).
#   3. Starts the pigpio daemon (thruster PWM + E-stop GPIO backend).
#   4. Adds the current user to the video/dialout groups.
#
# After it finishes: reboot, then verify with
#     ls -l /dev/ttyAMA0
#     i2cdetect -y 1
#     python3 -c "import pigpio; pi=pigpio.pi(); print('pigpio OK', pi.connected)"
#
# Then run the stack from Thonny (open main.py) or headlessly:
#     python3 main.py --no-simulate --hardware-test
#     python3 main.py --no-simulate --headless --auto-start \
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
  python3-smbus \
  python3-pigpio \
  pigpio \
  python3-picamera2 \
  python3-pil \
  python3-pil.imagetk \
  python3-tk

echo "==> Granting camera (video) and serial (dialout) access to $USER"
usermod -a -G video,dialout "$USER" || true

echo "==> Enabling + starting the pigpio daemon"
systemctl enable pigpiod
systemctl start pigpiod

echo
echo "Done. Reboot now so UART/I2C/group changes take effect:"
echo "    sudo reboot"
echo
echo "Post-boot verifications:"
echo "    ls -l /dev/ttyAMA0"
echo "    i2cdetect -y 1"
echo "    python3 -c \"import pigpio; pi=pigpio.pi(); print('pigpio OK', pi.connected)\""