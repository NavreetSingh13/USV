"""Real-hardware drivers (Raspberry Pi target).

Importing this package does NOT import pyserial/smbus2/pigpio/picamera2 —
those are pulled in lazily by the port backends and the factory. This keeps
`--simulate` runs dependency-free on any machine.

Drivers:
- :class:`NMEAGNSS` — serial NMEA 0183 GNSS (GGA/RMC/VTG)
- :class:`NMEACompatibleEchoSounder` — serial NMEA DPT/DBT depth
- :class:`NMEACompass` — serial NMEA HDT/HDG heading
- :class:`INA226Battery` — I2C INA226 power monitor
- :class:`ServoPWMThrusters` — two servo-PWM ESC outputs + command watchdog
- :class:`GPIOToggleEStop` — debounced GPIO emergency stop
- :class:`Picamera2Camera` — Raspberry Pi Camera via libcamera
- :func:`build_real_hardware` — construct the full bundle from ``AppConfig``
"""

from usv.hal.real.factory import RealHardwareBundle, build_real_hardware
from usv.hal.real.gpio_estop import GPIOToggleEStop
from usv.hal.real.ina226_battery import INA226Battery
from usv.hal.real.nmea_compass import NMEACompass
from usv.hal.real.nmea_echo import NMEACompatibleEchoSounder
from usv.hal.real.nmea_gnss import NMEAGNSS
from usv.hal.real.picamera2_camera import Picamera2Camera
from usv.hal.real.servo_pwm_thrusters import ServoPWMThrusters

__all__ = [
    "NMEAGNSS",
    "GPIOToggleEStop",
    "INA226Battery",
    "NMEACompass",
    "NMEACompatibleEchoSounder",
    "Picamera2Camera",
    "RealHardwareBundle",
    "ServoPWMThrusters",
    "build_real_hardware",
]
