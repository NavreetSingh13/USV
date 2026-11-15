"""Real-hardware bundle factory.

Constructs every real HAL driver (and its transport backend) from
``AppConfig``. This is the only place real hardware libraries are wired in.
Constructing the bundle requires the optional packages installed (pyserial,
smbus2, picamera2) and the PWM/GPIO backend (lgpio on-chip controller, or the
pigpio daemon running) — on a dev machine use ``--simulate`` instead.

Every physical parameter consumed here (baud rates, device paths, GPIO pins,
I2C address, shunt value, pulse endpoints) is configuration driven and MUST be
bench-validated before first power/water use; see docs/HARDWARE_SETUP.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from usv.config.schema import AppConfig
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CameraInterface,
    CompassInterface,
    DGPSInterface,
    GNSSInterface,
    ThrusterInterface,
    WiFiHaLowInterface,
)
from usv.hal.ports import PyserialSerialPort, Smbus2I2CBus, make_pwm_output
from usv.hal.real.dgps import RealDGPS
from usv.hal.real.ina226_battery import INA226Battery
from usv.hal.real.nmea_compass import NMEACompass
from usv.hal.real.nmea_gnss import NMEAGNSS
from usv.hal.real.picamera2_camera import Picamera2Camera
from usv.hal.real.servo_pwm_thrusters import ServoPWMThrusters
from usv.hal.real.wifi_halow import HaLowConfig, RealWiFiHaLow


@dataclass
class RealHardwareBundle:
    """Every real HAL device plus the transport/thread lifecycle.

    Each driver owns any I/O it opened: ``close()`` is idempotent and also
    stops background reader/watchdog threads and closes serial ports.
    """

    gnss: GNSSInterface
    thrusters: ThrusterInterface
    battery: BatteryMonitorInterface
    compass: CompassInterface | None = None
    camera: CameraInterface | None = None
    dgps: DGPSInterface | None = None
    wifi_halow: WiFiHaLowInterface | None = None

    def start(self) -> None:
        for name in ("gnss", "compass", "dgps", "wifi_halow"):
            dev = getattr(self, name)
            if dev is not None and hasattr(dev, "start"):
                dev.start()  # type: ignore[attr-defined]
        if hasattr(self.thrusters, "start"):
            self.thrusters.start()  # type: ignore[attr-defined]

    def close(self) -> None:
        for name in ("thrusters", "gnss", "compass", "dgps", "wifi_halow"):
            dev = getattr(self, name)
            if dev is not None and hasattr(dev, "close"):
                try:
                    dev.close()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 — shutdown best-effort
                    pass
        if self.camera is not None:
            try:
                self.camera.stop()
            except Exception:  # noqa: BLE001 — shutdown best-effort
                pass


def _open_serial_port(port: str, baud: int, timeout_s: float) -> Any:
    """Open a pyserial port. Returns None when no port is configured."""
    if not port:
        return None
    return PyserialSerialPort(port, baud, timeout_s)


def build_real_hardware(config: AppConfig) -> RealHardwareBundle:
    """Open transports and construct all real drivers.

    Raises ``USVError`` with a clear message if a required backend cannot be
    initialized (missing extra, daemon not running, or device path wrong) —
    the process should refuse to start rather than run with broken hardware.
    Any resources opened before a later failure are closed.
    """
    built: list[Any] = []

    try:
        # GNSS -----------------------------------------------------------------
        gnss_port = _open_serial_port(
            config.gnss.port, config.gnss.baud, config.gnss.timeout_s
        )
        gnss = NMEAGNSS(config.gnss, gnss_port)
        built.append(gnss)

        # DGPS (optional, for higher precision) -----------------------------------
        dgps: DGPSInterface | None = None
        if hasattr(config, "dgps") and config.dgps and getattr(config.dgps, "enabled", False):
            dgps = RealDGPS(
                port=config.dgps.port,
                baud=config.dgps.baud,
                rtcm_port=config.dgps.rtcm_port,
                rtcm_baud=config.dgps.rtcm_baud,
                timeout_s=config.dgps.timeout_s,
                max_fix_age_s=config.dgps.max_fix_age_s,
            )
            built.append(dgps)

        # Compass (optional) -----------------------------------------------------
        compass_port = None
        if config.compass.enabled and config.compass.port:
            compass_port = _open_serial_port(
                config.compass.port, config.compass.baud, config.compass.timeout_s
            )
        compass = (
            NMEACompass(config.compass, compass_port)
            if compass_port is not None
            else None
        )
        if compass is not None:
            built.append(compass)

        # Battery (I2C) -----------------------------------------------------------
        battery = INA226Battery(config.battery, Smbus2I2CBus(config.battery.i2c_bus))

        # Thrusters (PWM): backend from thrusters.pwm_backend ----------------------
        # "lgpio" = on-chip controller (no daemon), "pigpio" = pigpiod daemon.
        pwm_backend = config.thrusters.pwm_backend or "lgpio"
        left_pwm = make_pwm_output(
            pwm_backend,
            config.thrusters.left_esc_output,
            config.thrusters.pwm_frequency_hz,
        )
        right_pwm = make_pwm_output(
            pwm_backend,
            config.thrusters.right_esc_output,
            config.thrusters.pwm_frequency_hz,
        )
        thrusters = ServoPWMThrusters(config.thrusters, left_pwm, right_pwm)
        built.append(thrusters)

        # WiFi HaLow (optional, for remote areas) ----------------------------------
        wifi_halow: WiFiHaLowInterface | None = None
        if hasattr(config, "wifi_halow") and config.wifi_halow and getattr(config.wifi_halow, "enabled", False):
            halow_config = HaLowConfig(
                interface=getattr(config.wifi_halow, "interface", "wlan1"),
                ssid=getattr(config.wifi_halow, "ssid", "usv-halow"),
                password=getattr(config.wifi_halow, "password", "usv-halow-pass"),
                country_code=getattr(config.wifi_halow, "country_code", "US"),
                channel=getattr(config.wifi_halow, "channel", 1),
                bandwidth_mhz=getattr(config.wifi_halow, "bandwidth_mhz", 1),
                mcs_index=getattr(config.wifi_halow, "mcs_index", 0),
                tx_power_dbm=getattr(config.wifi_halow, "tx_power_dbm", 20),
            )
            # Need a logger instance - create a simple one if not available
            import tempfile

            from usv.logging import StructuredLogger
            halow_logger = StructuredLogger(Path(tempfile.gettempdir()) / "usv_halow_logs")
            wifi_halow = RealWiFiHaLow(halow_config, halow_logger)
            built.append(wifi_halow)

        # Camera (optional) ----------------------------------------------------------
        camera: CameraInterface | None = None
        if config.camera.enabled:
            camera = Picamera2Camera(config.camera)

        return RealHardwareBundle(
            gnss=gnss,
            thrusters=thrusters,
            battery=battery,
            compass=compass,
            camera=camera,
            dgps=dgps,
            wifi_halow=wifi_halow,
        )
    except Exception:
        for dev in built:
            closer = getattr(dev, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001 — cleanup best-effort
                    pass
        raise
