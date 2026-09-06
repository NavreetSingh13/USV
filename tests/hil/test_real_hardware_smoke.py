"""Hardware-in-the-loop smoke test — Raspberry Pi only.

Skips everywhere unless BOTH the platform is Linux **and** ``USV_HIL=1`` is
set (recommended to run only on the physical boat with the deployed config,
so nothing here can hurt a dev machine or an unattended test rig).

The smoke run builds the full real bundle from ``config/hardware.yaml`` and
asserts every subsystem reports healthy after a few seconds of reading —
NO thrust is ever commanded here.
"""

import os
import platform

import pytest

from usv.config.schema import load_config
from usv.hal.real.factory import build_real_hardware

pytestmark = pytest.mark.hil


def _skip_unless_hil() -> bool:
    if platform.system() != "Linux":
        return True
    return os.environ.get("USV_HIL") != "1"


skip = pytest.mark.skipif(
    _skip_unless_hil(),
    reason="USV_HIL=1 and Raspberry Pi (Linux) required for hardware-in-the-loop",
)


@skip
def test_real_hardware_bundle_health():
    import time

    config = load_config("config/hardware.yaml")
    bundle = build_real_hardware(config)
    bundle.start()
    try:
        time.sleep(3.0)
        assert bundle.gnss.is_healthy(), "GNSS not healthy after 3s"
        assert bundle.echo.is_healthy(), "echo sounder not healthy after 3s"
        assert bundle.battery.is_healthy(), "battery monitor not healthy after 3s"
        assert bundle.thrusters.is_healthy(), "thrusters not healthy"
        if bundle.compass is not None:
            assert bundle.compass.is_healthy(), "compass not healthy after 3s"
        if bundle.camera is not None:
            assert bundle.camera.is_healthy()
    finally:
        bundle.close()
