"""Unit tests for the on-chip ``lgpio`` PWM backend in ``usv.hal.ports``.

``LgpioPwmOutput`` must drive its channel exactly the way the bench-verified
``motor_test_1.py`` script does — ``gpio_claim_output`` then
``tx_servo(h, gpio, pulse_us, freq)`` — because that is the signal the ESCs
actually accept. A controller that rejects ``tx_servo`` (negative return code)
must fall back to the bit-bang thread without breaking construction.
"""

from __future__ import annotations

from usv.hal import ports


class _FakeLgpioModule:
    def __init__(self, tx_servo_rc: int = 0):
        self.tx_servo_rc = tx_servo_rc
        self.calls: list[tuple[int, int, int, float]] = []
        self.writes: list[tuple[int, int]] = []
        self.chip_closed = False

    def gpiochip_open(self, chip: int) -> int:
        return 0

    def gpiochip_close(self, handle: int) -> None:
        self.chip_closed = True

    def gpio_claim_output(self, handle: int, flags: int, gpio: int, level: int) -> None:
        pass

    def gpio_write(self, handle: int, gpio: int, level: int) -> None:
        self.writes.append((gpio, level))

    def tx_servo(
        self, handle: int, gpio: int, pulse_width: int, frequency: float
    ) -> int:
        self.calls.append((handle, gpio, pulse_width, float(frequency)))
        return self.tx_servo_rc


class _FakeChip:
    """Stand-in for ``ports._LGPIO_CHIP`` (the shared refcounted handle)."""

    def __init__(self, mod: _FakeLgpioModule):
        self._mod = mod
        self.released = False

    def acquire(self) -> tuple[_FakeLgpioModule, int]:
        return self._mod, 0

    def release(self) -> None:
        self.released = True


def test_lgpio_tx_servo_path_drives_channels(monkeypatch):
    fake = _FakeLgpioModule(tx_servo_rc=0)
    chip = _FakeChip(fake)
    monkeypatch.setattr(ports, "_LGPIO_CHIP", chip)

    out = ports.LgpioPwmOutput(12, frequency_hz=50.0)
    assert out.tx_servo_active
    assert out.healthy
    assert out.last_pulse_us == 0

    # Probe used an "off" (0 us) pulse at the configured frequency.
    assert fake.calls == [(0, 12, 0, 50.0)]

    out.set_pulse_us(1500)
    # The bench-validated signal: tx_servo(h, GPIO, pulse_us, 50).
    assert fake.calls[-1] == (0, 12, 1500, 50.0)
    assert out.last_pulse_us == 1500

    out.set_frequency(50)
    assert fake.calls[-1] == (0, 12, 1500, 50.0)  # re-issues the pulse

    out.stop()
    assert fake.calls[-1][2] == 0  # pulse_width 0 == servo output off
    assert out.last_pulse_us == 0

    out.close()
    # close() turns the channel off (best-effort) and releases the chip.
    assert chip.released
    assert out.last_pulse_us == 0
    assert not out.healthy


def test_lgpio_falls_back_to_bitbang_when_tx_servo_unsupported(monkeypatch):
    fake = _FakeLgpioModule(tx_servo_rc=-9)
    chip = _FakeChip(fake)
    monkeypatch.setattr(ports, "_LGPIO_CHIP", chip)

    out = ports.LgpioPwmOutput(13, frequency_hz=50.0)
    assert not out.tx_servo_active
    assert out._thread is not None
    # Only the failed probe hit tx_servo; pulse writes are software-driven.
    assert len(fake.calls) == 1

    out.set_pulse_us(1500)
    assert out.last_pulse_us == 1500
    out.stop()
    assert out.last_pulse_us == 0

    out.close()
    assert chip.released
