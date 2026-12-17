"""Screen-Pi deployment folder.

Contents:

* ``kiosk/`` — the kiosk layer, the Python package that runs on the screen Pi
* ``config/screen.yaml`` — the screen Pi's own config, separate from the
  console's ``ground_station.yaml``
* ``build_bundle.py`` — produces the single self-contained folder that is
  copied to the Pi, combining ``kiosk/`` with ``ground_station/``
* ``setup_pi.sh`` — one-time installation on the screen Pi
* ``services/usv-screen.service`` — the systemd unit
* ``docs/`` — deployment and, importantly, the range-test procedure
"""
