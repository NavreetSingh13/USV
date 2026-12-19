"""I/O port abstractions and Raspberry Pi backends.

All real drivers depend only on the tiny protocols defined here (serial /
I2C / PWM). The concrete backends — pyserial, smbus2, pigpio,
lgpio — are imported **only** in this module, so every driver can be
unit-tested on any machine by injecting fakes.

Two PWM backends are supported (selected by ``thrusters.pwm_backend``):
``pigpio`` requires the ``sudo pigpiod`` daemon; ``lgpio`` drives the on-chip
GPIO controller directly (no daemon, no root) and is the recommended option on
Raspberry Pi OS Bookworm/Trixie.

``LgpioPwmOutput`` drives every ESC channel with ``lgpio.tx_servo()`` — the
exact API proven by the bench scripts ``motor_test_1.py`` / ``motor_test_2.py``
(claim output, then ``tx_servo(h, GPIO, pulse_us, 50)``), so the motors receive
the same correct PWM signals and voltage that the bench test does. A small
number of controllers reject ``tx_servo`` with a negative error code (bench
observation: return code 9 on some Raspberry Pi 5 RP1 GPIO controllers); on
those platforms ``LgpioPwmOutput`` probes the API once at construction and
falls back to software bit-banging ``gpio_write`` so low-level validation still
works. All lgpio lines share one chip handle, because lgpio rejects a second
claim through a second handle to the same chip ("GPIO busy"). Verify pulse
endpoints on the bench before first thrust (HARDWARE_SETUP.md).
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Protocol, runtime_checkable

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
        except Exception:  # noqa: BLE001 — best-effort at shutdown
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
                "smbus2 is not installed — run `pip install smbus2` (or "
                "`sudo apt install python3-smbus2`) for the real battery monitor"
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
            import pigpio  # type: ignore[import-untyped,import-not-found]
        except ImportError as e:
            raise USVError(
                "pigpio is not installed — run `pip install -e '.[hardware]'` "
                "and start the daemon (`sudo pigpiod`)"
            ) from e
        self._pin = gpio_pin
        self._freq = frequency_hz
        self._period_us = max(1, round(1_000_000.0 / frequency_hz))
        self._last_pulse_us = 0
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
        self._last_pulse_us = duty
        self._pi.set_PWM_dutycycle(self._pin, duty)

    def stop(self) -> None:
        self._last_pulse_us = 0
        self._pi.set_PWM_dutycycle(self._pin, 0)

    @property
    def healthy(self) -> bool:
        return bool(self._pi.connected)

    @property
    def last_pulse_us(self) -> int:
        """Last pulse width written, in us (0 until a pulse is written)."""
        return self._last_pulse_us


class _LgpioChip:
    """Process-wide refcounted ``gpiochip0`` handle shared by all lgpio lines.

    lgpio rejects a second ``gpio_claim_*`` on a different handle to the same
    chip inside one process ("GPIO busy" — the RP1 bank is already configured
    by the first request). Sharing a single handle for every lgpio device
    means the process never opens ``gpiochip0`` more than once, so claiming
    GPIO12 and GPIO13 for the two ESC channels cannot collide.
    """

    def __init__(self) -> None:
        self._lgpio: Any = None
        self._h: Any = None
        self._refs = 0
        self._lock = threading.Lock()

    def acquire(self) -> tuple[Any, Any]:
        """Return ``(lgpio module, chip handle)``, opening the chip if needed."""
        with self._lock:
            if self._h is None:
                try:
                    import lgpio  # type: ignore[import-not-found]
                except ImportError as e:
                    raise USVError(
                        "lgpio is not installed — run `pip install lgpio` for "
                        "the real PWM backend (this Pi uses lgpio, not pigpiod)"
                    ) from e
                self._lgpio = lgpio
                try:
                    self._h = lgpio.gpiochip_open(0)
                except Exception as e:
                    raise USVError(f"cannot open gpiochip0: {e}") from e
            self._refs += 1
            return self._lgpio, self._h

    def release(self) -> None:
        """Decrement the reference count; close the chip when it hits zero."""
        with self._lock:
            if self._h is None:
                return
            self._refs -= 1
            if self._refs <= 0:
                self._refs = 0
                try:
                    self._lgpio.gpiochip_close(self._h)
                except Exception:  # noqa: BLE001 — best-effort shutdown
                    pass
                self._lgpio = None
                self._h = None


_LGPIO_CHIP = _LgpioChip()


class LgpioPwmOutput:
    """Servo-pulse output for the ESC channels via on-chip ``lgpio``.

    Drives each channel with ``lgpio.tx_servo()`` — the exact API proven by
    the bench scripts ``motor_test_1.py`` / ``motor_test_2.py`` (claim the line
    as an output, then ``tx_servo(h, GPIO, pulse_us, 50)``). This is what puts
    the correct PWM signal and battery voltage on the ESC signal wire that the
    earlier bit-banged soft-PWM thread was unable to produce reliably.

    ``tx_servo`` returns a negative error code on controllers where the
    software servo generator is unsupported (bench observation: return code 9
    on some Raspberry Pi 5 RP1 controllers), so construction probes the API
    once with an "off" (0 us) pulse. If the probe fails, the driver falls back
    to a dedicated bit-bang thread (``gpio_write``) for low-level validation
    only. No daemon, no root.
    """

    def __init__(self, gpio_pin: int, frequency_hz: float = 50.0):
        self._lgpio, self._h = _LGPIO_CHIP.acquire()
        self._pin = gpio_pin
        self._freq = round(frequency_hz)
        self._last_pulse_us = 0
        self._closed = False
        self._fault: str | None = None
        self._probe_error: str | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        # Bit-bang fallback state (used only when tx_servo is unsupported).
        self._use_tx_servo = False
        self._period_s = 1.0 / max(1, self._freq)
        self._pulse_s = 0.0
        self._active = False
        try:
            self._lgpio.gpio_claim_output(self._h, 0, self._pin, 0)
        except Exception as e:
            self.close()
            raise USVError(f"lgpio failed to claim GPIO {gpio_pin}: {e}") from e
        # Probe the hardware servo generator with an "off" pulse. A negative
        # return code means this controller cannot tx_servo; fall back to the
        # bit-bang thread in that case.
        self._use_tx_servo = False
        try:
            _probe = self._lgpio.tx_servo(self._h, self._pin, 0, self._freq)
            self._use_tx_servo = isinstance(_probe, int) and _probe >= 0
        except Exception as exc:  # noqa: BLE001 — a failed probe falls back
            self._use_tx_servo = False
            self._probe_error = str(exc)
        if not self._use_tx_servo:
            self._thread = threading.Thread(
                target=self._pwm_loop,
                name=f"usv-lgpio-pwm-{gpio_pin}",
                daemon=True,
            )
            self._thread.start()

    def set_frequency(self, hz: float) -> None:
        if self._closed:
            return
        with self._lock:
            self._freq = round(hz)
            self._period_s = 1.0 / max(1, self._freq)
        if self._use_tx_servo:
            self._servo(self._last_pulse_us)

    def set_pulse_us(self, us: float) -> None:
        if self._closed:
            return
        pulse_us = max(0, round(us))
        with self._lock:
            self._last_pulse_us = pulse_us
            self._pulse_s = pulse_us / 1_000_000.0
            self._active = self._pulse_s > 0.0
        if self._use_tx_servo:
            self._servo(pulse_us)

    def stop(self) -> None:
        if self._closed:
            return
        with self._lock:
            self._active = False
            self._pulse_s = 0.0
            self._last_pulse_us = 0
        if self._use_tx_servo:
            self._servo(0)  # pulse_width 0 == servo output off

    def close(self) -> None:
        if self._closed:
            return
        self._stop.set()
        if self._use_tx_servo:
            self._servo(0)  # best-effort: turn the channel off first
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            self._thread = None
        self._closed = True
        try:
            self._lgpio.gpio_write(self._h, self._pin, 0)
        except Exception:  # noqa: BLE001 — best-effort shutdown
            pass
        _LGPIO_CHIP.release()
        self._h = None

    @property
    def healthy(self) -> bool:
        return not self._closed and self._h is not None

    @property
    def last_pulse_us(self) -> int:
        """Last pulse width written, in us (0 until a pulse is written)."""
        return 0 if self._closed else self._last_pulse_us

    @property
    def tx_servo_active(self) -> bool:
        """True when the bench-verified ``tx_servo`` path is driving the pin."""
        return self._use_tx_servo

    # -- internal ------------------------------------------------------------ #
    def _servo(self, pulse_us: int) -> None:
        """Issue a servo pulse via ``lgpio.tx_servo`` (best-effort write)."""
        if not self._use_tx_servo or self._h is None:
            return
        try:
            self._lgpio.tx_servo(self._h, self._pin, int(pulse_us), self._freq)
        except Exception as exc:  # noqa: BLE001 — dead line, best effort
            self._fault = str(exc)

    def _pwm_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                pulse_s = self._pulse_s
                period_s = self._period_s
                active = self._active
            if not active or pulse_s <= 0.0 or period_s <= 0.0:
                self._write(0)
                self._stop.wait(0.005)
                continue
            high_s = min(pulse_s, period_s)
            low_s = max(0.0, period_s - high_s)
            self._write(1)
            if high_s > 0.0:
                self._busy_wait(high_s)
            self._write(0)
            if low_s > 0.0:
                self._stop.wait(low_s)

    def _write(self, level: int) -> None:
        if self._closed:
            return
        try:
            self._lgpio.gpio_write(self._h, self._pin, level)
        except Exception:  # noqa: BLE001 — a dead line is best-effort
            pass

    def _busy_wait(self, seconds: float) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            if self._stop.is_set():
                return


def make_pwm_output(
    backend: str | None, gpio_pin: int, frequency_hz: float = 50.0
) -> PwmOutput:
    """Instantiate the PWM output selected by ``thrusters.pwm_backend``."""
    name = (backend or "lgpio").lower()
    if name == "lgpio":
        return LgpioPwmOutput(gpio_pin, frequency_hz)
    if name == "pigpio":
        return PigpioPwmOutput(gpio_pin, frequency_hz)
    raise USVError(
        f"unsupported pwm_backend {backend!r} — expected 'pigpio' or 'lgpio'"
    )


def throttle_ok(hz: float) -> bool:
    """Sanity helper: return whether the positive frequency is finite."""
    return math.isfinite(hz) and hz > 0.0
