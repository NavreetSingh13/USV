"""Real-hardware bundle factory.

Constructs every real HAL driver (and its transport backend) from
``AppConfig``. This is the only place real hardware libraries are wired in.
Constructing the bundle requires the optional packages installed (pyserial,
smbus2, picamera2) and the pigpio daemon running — on a dev machine use
``--simulate`` instead.

Every physical parameter consumed here (baud rates, device paths, GPIO pins,
I2C address, shunt value, pulse endpoints, E-stop polarity) is configuration
driven and MUST be bench-validated before first power/water use; see
docs/HARDWARE_ASSUMPTIONS.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from usv.config.schema import AppConfig
from usv.exceptions import USVError
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CameraInterface,
    CompassInterface,
    EchoSounderInterface,
    EStopInterface,
    GNSSInterface,
    ThrusterInterface,
)
from usv.hal.ports import (
    PigpioGpioInput,
    PigpioPwmOutput,
    PyserialSerialPort,
    Smbus2I2CBus,
)
from usv.hal.real.gpio_estop import GPIOToggleEStop
from usv.hal.real.ina226_battery import INA226Battery
from usv.hal.real.nmea_compass import NMEACompass
from usv.hal.real.nmea_echo import NMEACompatibleEchoSounder
from usv.hal.real.nmea_gnss import NMEAGNSS
from usv.hal.real.picamera2_camera import Picamera2Camera
from usv.hal.real.servo_pwm_thrusters import ServoPWMThrusters


@dataclass
class RealHardwareBundle:
    """Every real HAL device plus the transport/thread lifecycle.

    Each driver owns any I/O it opened: ``close()`` is idempotent and also
    stops background reader/watchdog threads and closes serial ports.
    """

    gnss: GNSSInterface
    thrusters: ThrusterInterface
    echo: EchoSounderInterface
    battery: BatteryMonitorInterface
    estop: EStopInterface
    compass: CompassInterface | None = None
    camera: CameraInterface | None = None

    def start(self) -> None:
        for name in ("gnss", "echo", "compass"):
            dev = getattr(self, name)
            if dev is not None and hasattr(dev, "start"):
                dev.start()  # type: ignore[attr-defined]
        if hasattr(self.thrusters, "start"):
            self.thrusters.start()  # type: ignore[attr-defined]

    def close(self) -> None:
        for name in ("thrusters", "gnss", "echo", "compass"):
            dev = getattr(self, name)
            if dev is not None and hasattr(dev, "close"):
                try:
                    dev.close()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001, S110 — shutdown best-effort
                    pass
        if self.camera is not None:
            try:
                self.camera.stop()
            except Exception:  # noqa: BLE001, S110 — shutdown best-effort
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

        # Echo sounder ----------------------------------------------------------
        if not config.echo_sounder.port:
            raise USVError(
                "echo_sounder.port is not configured — a depth source is "
                "required for bathymetry missions"
            )
        echo_port = _open_serial_port(
            config.echo_sounder.port,
            config.echo_sounder.baud,
            config.echo_sounder.timeout_s,
        )
        echo = NMEACompatibleEchoSounder(config.echo_sounder, echo_port)
        built.append(echo)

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

        # Thrusters (pigpio PWM) + E-stop (pigpio GPIO) -----------------------------
        left_pwm = PigpioPwmOutput(
            config.thrusters.left_esc_output, config.thrusters.pwm_frequency_hz
        )
        right_pwm = PigpioPwmOutput(
            config.thrusters.right_esc_output, config.thrusters.pwm_frequency_hz
        )
        thrusters = ServoPWMThrusters(config.thrusters, left_pwm, right_pwm)
        built.append(thrusters)

        estop = GPIOToggleEStop(PigpioGpioInput(config.estop.gpio_pin), config.estop)

        # Camera (optional) ----------------------------------------------------------
        camera: CameraInterface | None = None
        if config.camera.enabled:
            camera = Picamera2Camera(config.camera)

        return RealHardwareBundle(
            gnss=gnss,
            thrusters=thrusters,
            echo=echo,
            battery=battery,
            estop=estop,
            compass=compass,
            camera=camera,
        )
    except Exception:
        for dev in built:
            closer = getattr(dev, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001, S110 — cleanup best-effort
                    pass
        raise
