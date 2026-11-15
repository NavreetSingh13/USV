"""Real thruster driver: two servo-style PWM outputs with a command watchdog.

Drives two brushed/bidirectional ESCs accepting a 50 Hz servo-PWM pulse.
Critical safety behavior:

- If ``enable()`` has not been called, ``set_thrust`` is ignored (mirrors the
  simulated driver so higher layers behave identically).
- A watchdog thread returns both channels to the configured neutral pulse if
  no new command arrives within ``command_timeout_s``. This guards against a
  wedged control loop leaving thrusters powered.

The pulse endpoints (min/neutral/max) and invert flags are ESC-model
assumptions that MUST be bench-validated before first thrust
(``TODO(HARDWARE_VALIDATION)``, HARDWARE_SETUP.md §4).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from usv.config.schema import ThrusterConfig
from usv.hal.interfaces import ThrusterInterface
from usv.hal.ports import PwmOutput
from usv.hal.pwm import (
    thrust_pct_to_pulse_us,
    validate_endpoints,
)

NowFn = Callable[[], float]


class ServoPWMThrusters(ThrusterInterface):
    """Two-channel servo-PWM ESC driver implementing ThrusterInterface."""

    def __init__(
        self,
        config: ThrusterConfig,
        left_pwm: PwmOutput,
        right_pwm: PwmOutput,
        now_fn: NowFn = time.monotonic,
    ):
        validate_endpoints(
            config.min_pulse_us, config.neutral_pulse_us, config.max_pulse_us
        )
        self._config = config
        self._left = left_pwm
        self._right = right_pwm
        self._now = now_fn
        self._enabled = False
        self._last_left = 0.0
        self._last_right = 0.0
        self._last_cmd_at = self._now()
        self._fault: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------------
    def start(self) -> None:
        """Start the command-timeout watchdog thread (safety critical)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._watchdog_loop, name="usv-thruster-watchdog", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        try:
            self.stop()
        except Exception:  # noqa: BLE001 — shutdown must never raise
            pass
        for pwm in (self._left, self._right):
            closer = getattr(pwm, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001 — best-effort shutdown
                    pass

    # -- ThrusterInterface ------------------------------------------------------
    def enable(self) -> None:
        with self._lock:
            self._enabled = True
            self._last_left = 0.0
            self._last_right = 0.0
            self._fault = None
        self._send(0.0, 0.0)

    def disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._last_left = 0.0
            self._last_right = 0.0
        self._send(0.0, 0.0)

    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        with self._lock:
            if not self._enabled:
                return
            self._last_left = max(-100.0, min(100.0, left_pct))
            self._last_right = max(-100.0, min(100.0, right_pct))
            self._last_cmd_at = self._now()
        self._send(self._last_left, self._last_right)

    def stop(self) -> None:
        with self._lock:
            self._last_left = 0.0
            self._last_right = 0.0
            self._last_cmd_at = self._now()
        self._send(0.0, 0.0)

    def is_healthy(self) -> bool:
        return self._fault is None and self._left.healthy and self._right.healthy

    # -- internal ---------------------------------------------------------------
    def _send(self, left_pct: float, right_pct: float) -> None:
        left_us = thrust_pct_to_pulse_us(
            left_pct,
            self._config.min_pulse_us,
            self._config.neutral_pulse_us,
            self._config.max_pulse_us,
            self._config.motor_invert_left,
        )
        right_us = thrust_pct_to_pulse_us(
            right_pct,
            self._config.min_pulse_us,
            self._config.neutral_pulse_us,
            self._config.max_pulse_us,
            self._config.motor_invert_right,
        )
        try:
            self._left.set_pulse_us(left_us)
            self._left.set_frequency(self._config.pwm_frequency_hz)
            self._right.set_pulse_us(right_us)
            self._right.set_frequency(self._config.pwm_frequency_hz)
        except Exception:  # noqa: BLE001 — any channel failure is a fault
            self._fault = "PWM write failed"

    def _watchdog_loop(self) -> None:
        """Neutralize both channels if the command stream goes silent."""
        period = 0.1
        while not self._stop.wait(period):
            with self._lock:
                silent_for = self._now() - self._last_cmd_at
            self._maybe_neutralize(silent_for)

    def _maybe_neutralize(self, silent_for: float) -> None:
        """If enabled and no command for longer than the timeout, neutralize.

        This is factored out of the loop so it is directly deterministic-
        testable. Called from the watchdog thread and from tests.
        """
        with self._lock:
            enabled = self._enabled
        if enabled and silent_for > self._config.command_timeout_s:
            self._send(0.0, 0.0)
            with self._lock:
                self._last_left = 0.0
                self._last_right = 0.0
            self._fault = "command timeout; thrust neutralized"

    @property
    def last_left(self) -> float:
        return self._last_left

    @property
    def last_right(self) -> float:
        return self._last_right

    @property
    def last_left_pulse_us(self) -> int | None:
        """Last pulse width actually written to the left channel, in us."""
        return getattr(self._left, "last_pulse_us", None)

    @property
    def last_right_pulse_us(self) -> int | None:
        """Last pulse width actually written to the right channel, in us."""
        return getattr(self._right, "last_pulse_us", None)

    @property
    def enabled(self) -> bool:
        return self._enabled
