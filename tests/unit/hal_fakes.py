"""Shared fakes for exercising real HAL drivers without hardware."""

from datetime import datetime, timezone

from usv.models import DepthRecord, GNSSRecord


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class FakeClock:
    """Injectable ``monotonic`` replacement for deterministic time tests."""

    def __init__(self, start: float = 0.0):
        self._t = start

    def time(self) -> float:
        return self._t

    def advance(self, seconds: float) -> None:
        self._t += seconds


class FakeSerialPort:
    """In-memory byte stream implementing hal.ports.SerialPort."""

    def __init__(self, name: str = "/dev/fake0"):
        self._name = name
        self._buffer = bytearray()
        self.is_open = True

    def write_bytes(self, data: bytes) -> None:
        assert self.is_open, "cannot write to a closed port"
        self._buffer.extend(data)

    def read(self, size: int) -> bytes:
        if not self._buffer:
            return b""
        chunk = bytes(self._buffer[:size])
        del self._buffer[:size]
        return chunk

    def close(self) -> None:
        self.is_open = False

    @property
    def name(self) -> str:
        return self._name


class FakeI2CBus:
    """Register-mapped fake implementing hal.ports.I2CBus."""

    def __init__(self):
        self.registers: dict[int, int] = {}
        self.writes: list[tuple[int, int, int]] = []
        self.fail_next_read = False

    def read_u16(self, address: int, register: int) -> int:
        if self.fail_next_read:
            self.fail_next_read = False
            raise OSError("simulated I2C read failure")
        return self.registers.get(register, 0x0000)

    def write_u16(self, address: int, register: int, value: int) -> None:
        self.writes.append((address, register, value))
        self.registers[register] = value

    def read_bytes(self, address: int, register: int, length: int) -> bytes:
        value = self.read_u16(address, register)
        return bytes([(value >> 8) & 0xFF, value & 0xFF])


class FakePwm:
    """Records pulse/frequency writes; implements hal.ports.PwmOutput."""

    def __init__(self, healthy: bool = True):
        self.healthy = healthy
        self.pulses_us: list[float] = []
        self.frequencies_hz: list[float] = []

    def set_frequency(self, hz: float) -> None:
        self.frequencies_hz.append(hz)

    def set_pulse_us(self, us: float) -> None:
        self.pulses_us.append(us)

    def stop(self) -> None:
        self.pulses_us.append(0.0)

    @property
    def last_pulse_us(self) -> float | None:
        return self.pulses_us[-1] if self.pulses_us else None


class FakeDigitalInput:
    """Programmable GPIO input implementing hal.ports.DigitalInput."""

    def __init__(self, value: bool = True):
        self.value = value

    def read(self) -> bool:
        return self.value


# --------------------------------------------------------------------------- #
# Whole-device fakes implementing the HAL interface Protocols. These let the
# Application startup/self-test be exercised with "$simulate=False" on any
# machine (the bundle factory is monkeypatched out in the tests).
# --------------------------------------------------------------------------- #
class FakeGNSS:
    def __init__(self, healthy: bool = True, record: GNSSRecord | None = None):
        self._healthy = healthy
        self._record = record or GNSSRecord(
            timestamp=_now_iso(),
            lat=37.82,
            lon=-122.47,
            alt_m=0.0,
            fix_quality=1,
            hdop=1.2,
            num_sats=10,
            speed_mps=0.0,
            course_deg=0.0,
        )

    def read(self):
        return self._record if self._healthy else None

    def is_healthy(self) -> bool:
        return self._healthy


class FakeEchoSounder:
    def __init__(self, healthy: bool = True):
        self._healthy = healthy

    def read(self):
        if not self._healthy:
            return None
        return DepthRecord(timestamp=_now_iso(), depth_m=4.5, lat=37.82, lon=-122.47)

    def is_healthy(self) -> bool:
        return self._healthy


class FakeCompass:
    def __init__(self, healthy: bool = True):
        self._healthy = healthy

    def read_heading_deg(self) -> float | None:
        return 90.0 if self._healthy else None

    def is_healthy(self) -> bool:
        return self._healthy


class FakeThrusters:
    def __init__(self, healthy: bool = True):
        self._healthy = healthy
        self._enabled = False

    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        pass

    def stop(self) -> None:
        pass

    def is_healthy(self) -> bool:
        return self._healthy

    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False

    @property
    def last_left(self) -> float:
        return 0.0

    @property
    def last_right(self) -> float:
        return 0.0


class FakeBattery:
    def __init__(
        self,
        healthy: bool = True,
        voltage_v: float = 24.0,
        current_a: float = 2.0,
    ):
        self._healthy = healthy
        self._voltage = voltage_v
        self._current = current_a
        self._ts = _now_iso()

    def read_voltage(self) -> float:
        self._ts = _now_iso()
        return self._voltage

    def read_current(self) -> float:
        return self._current

    def read_power(self) -> float:
        return self._voltage * self._current

    def read_percent(self) -> float | None:
        return 90.0 if self._healthy else None

    def read_temperature(self) -> float | None:
        return 25.0

    def is_healthy(self) -> bool:
        return self._healthy

    def timestamp(self) -> str:
        return self._ts


class FakeEStop:
    def __init__(self, triggered: bool = False):
        self._triggered = triggered

    def is_triggered(self) -> bool:
        return self._triggered


class FakeCamera:
    def __init__(self, healthy: bool = True):
        self._healthy = healthy

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def capture_frame(self) -> bytes | None:
        return b"\xff\xd8"

    def is_healthy(self) -> bool:
        return self._healthy


class FakeRealHardwareBundle:
    """Stand-in for usv.hal.real.factory.RealHardwareBundle."""

    def __init__(
        self,
        gnss=None,
        thrusters=None,
        echo=None,
        battery=None,
        estop=None,
        compass=None,
        camera=None,
    ):
        self.gnss = gnss if gnss is not None else FakeGNSS()
        self.thrusters = thrusters if thrusters is not None else FakeThrusters()
        self.echo = echo if echo is not None else FakeEchoSounder()
        self.battery = battery if battery is not None else FakeBattery()
        self.estop = estop if estop is not None else FakeEStop()
        self.compass = compass
        self.camera = camera
        self._closed = False

    def start(self) -> None:
        pass

    def close(self) -> None:
        self._closed = True
