"""I/O port abstractions and Raspberry Pi backends.

All real drivers depend only on the tiny protocols defined here (serial /
I2C / PWM / GPIO input). The concrete backends — pyserial, smbus2, pigpio —
are imported **only** in this module, so every driver can be unit-tested on
any machine by injecting fakes.

Real Raspberry Pi additions you must install and verify before first use
(see docs/HARDWARE_SETUP.md):

- ``pip install pyserial smbus2 pigpio``
- start the pigpio daemon: ``sudo pigpiod``
- run ``usv-run --no-simulate --hardware-test`` and check the pulse endpoints
  with an o-scope / servo tester before using thrusters for real.
"""

from __future__ import annotations

import math
from typing import Protocol, runtime_checkable

from usv.exceptions import HardwareFaultError, USVError


@runtime_checkable
class SerialPort(Protocol):
    """Byte-stream interface (pyserial-compatible subset)."""

    @property
    def is_open(self) -> bool: ...

    def read(self, size: int) -> bytes: ...

    def close(self) -> None: ...

    @property
    def name(self) -> str: ...


class PyserialSerialPort:
    """pyserial-backed SerialPort. Imported lazily so simulation on a dev
    machine never requires pyserial."""

    def __init__(self, port: str, baud: int, timeout_s: float):
        try:
            import serial  # type: ignore[import-not-found]
        except ImportError as e:
            raise USVError(
                "pyserial is not installed — run `pip install -e '.[hardware]'` "
                "for real serial drivers"
            ) from e
        try:
            self._serial = serial.Serial(
                port=port,
                baudrate=baud,
                timeout=timeout_s,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                xonxoff=False,
                rtscts=False,
            )
        except serial.SerialException as e:
            raise USVError(
                f"cannot open serial port {port} @ {baud}: {e} — verify the "
                "device path and baud with a serial terminal first"
            ) from e
        self._name = port

    @property
    def is_open(self) -> bool:
        return bool(self._serial.is_open)

    def read(self, size: int) -> bytes:
        return self._serial.read(size)

    def close(self) -> None:
        try:
            self._serial.close()
        except Exception:  # noqa: BLE001, S110 — best-effort at shutdown
            pass

    @property
    def name(self) -> str:
        return self._name


@runtime_checkable
class I2CBus(Protocol):
    def read_u16(self, address: int, register: int) -> int: ...

    def write_u16(self, address: int, register: int, value: int) -> None: ...

    def read_bytes(self, address: int, register: int, length: int) -> bytes: ...


class Smbus2I2CBus:
    """smbus2-backed I2C bus.

    Multi-byte reads/writes use ``read_i2c_block_data`` so byte order is the
    raw wire order (INA226 registers are little-endian; MSB is transmitted
    first). Do not use ``read_word_data`` here — its SMBus word assembly
    differs from the INA226 register layout.
    """

    def __init__(self, bus_number: int, speed_hz: int = 100_000):
        try:
            import smbus2  # type: ignore[import-not-found]
        except ImportError as e:
            raise USVError(
                "smbus2 is not installed — run `pip install -e '.[hardware]'` "
                "for the real battery monitor"
            ) from e
        try:
            self._bus = smbus2.SMBus(bus_number)
        except OSError as e:
            raise USVError(f"cannot open I2C bus {bus_number}: {e}") from e
        self._bus_number = bus_number

    def read_u16(self, address: int, register: int) -> int:
        data = self.read_bytes(address, register, 2)
        return (data[0] << 8) | data[1]

    def write_u16(self, address: int, register: int, value: int) -> None:
        self._bus.write_i2c_block_data(
            address, register, [(value >> 8) & 0xFF, value & 0xFF]
        )

    def read_bytes(self, address: int, register: int, length: int) -> bytes:
        data = self._bus.read_i2c_block_data(address, register, length)
        if len(data) != length:
            raise HardwareFaultError(
                "battery",
                f"I2C short read from {address:#x} reg 0x{register:02x}: "
                f"{len(data)}/{length} bytes",
                "I2C_SHORT_READ",
            )
        return bytes(data)


@runtime_checkable
class PwmOutput(Protocol):
    def set_frequency(self, hz: float) -> None: ...

    def set_pulse_us(self, us: float) -> None: ...

    def stop(self) -> None: ...

    @property
    def healthy(self) -> bool: ...


class PigpioPwmOutput:
    """Hardware PWM pulse output via pigpio (default frequency 50 Hz).

    The pigpio daemon must be running (``sudo pigpiod``). Pulse width is set
    with microsecond resolution by mapping the 50 Hz period (20 ms) onto the
    PWM range.

    Honest note: exact pulse shape/timing on the real ESC output must be
    verified on the bench before any first thrust commands (HARDWARE_SETUP.md).
    """

    def __init__(self, gpio_pin: int, frequency_hz: float = 50.0):
        try:
            import pigpio  # type: ignore[import-not-found]
        except ImportError as e:
            raise USVError(
                "pigpio is not installed — run `pip install -e '.[hardware]'` "
                "and start the daemon (`sudo pigpiod`)"
            ) from e
        self._pin = gpio_pin
        self._freq = frequency_hz
        self._period_us = max(1, round(1_000_000.0 / frequency_hz))
        self._pi = pigpio.pi()
        if not self._pi.connected:
            raise USVError("pigpio daemon not reachable — start it with `sudo pigpiod`")
        try:
            self._pi.set_mode(self._pin, pigpio.OUTPUT)
            self.set_frequency(frequency_hz)
        except Exception as e:
            raise USVError(f"pigpio setup failed on pin {gpio_pin}: {e}") from e

    def set_frequency(self, hz: float) -> None:
        self._pi.set_PWM_frequency(self._pin, hz)
        self._pi.set_PWM_range(self._pin, self._period_us)

    def set_pulse_us(self, us: float) -> None:
        duty = max(0, min(self._period_us, round(us)))
        self._pi.set_PWM_dutycycle(self._pin, duty)

    def stop(self) -> None:
        self._pi.set_PWM_dutycycle(self._pin, 0)

    @property
    def healthy(self) -> bool:
        return bool(self._pi.connected)


@runtime_checkable
class DigitalInput(Protocol):
    def read(self) -> bool: ...


class PigpioGpioInput:
    """GPIO digital input via pigpio (polled by the caller)."""

    def __init__(self, gpio_pin: int):
        try:
            import pigpio  # type: ignore[import-not-found]
        except ImportError as e:
            raise USVError(
                "pigpio is not installed — run `pip install -e '.[hardware]'`"
            ) from e
        self._pin = gpio_pin
        self._pi = pigpio.pi()
        if not self._pi.connected:
            raise USVError("pigpio daemon not reachable — start it with `sudo pigpiod`")
        self._pi.set_mode(self._pin, pigpio.INPUT)
        self._pi.set_pull_up_down(self._pin, pigpio.PUD_UP)

    def read(self) -> bool:
        return bool(self._pi.read(self._pin))


def throttle_ok(hz: float) -> bool:
    """Sanity helper: return whether the positive frequency is finite."""
    return math.isfinite(hz) and hz > 0.0
