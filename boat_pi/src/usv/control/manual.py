"""Bounded attended manual control.

The autonomous stack never accepts a raw motor command. Manual driving is the
one deliberate exception, and it lives here rather than inside
:class:`~usv.mission.executor.MissionExecutor` so that the two control loops can
never write the thrusters at the same time.

Safety properties, in order of importance:

* **It must be entered explicitly.** :meth:`ManualController.start` is only
  called after the ground station sends ``MANUAL`` and the application has
  stopped any running mission.
* **Setpoints are bounded and ramped.** The operator cannot ask for more than
  :class:`ManualLimits` allows, and the output cannot step instantly from full
  ahead to full astern.
* **It fails stopped.** If a fresh setpoint does not arrive within
  ``command_timeout_s`` (link loss, UI crash, operator walked away), the
  controller zeros thrust and marks itself inactive. There is no "keep the last
  command" behaviour, by design.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from usv.control.thrust_mixer import differential_mix
from usv.hal.interfaces import ThrusterInterface

#: Hard ceiling applied even if a caller asks for more. These are the numbers
#: that make "manual control" something an operator can recover from.
MANUAL_MAX_THROTTLE_PCT = 60.0
MANUAL_MAX_STEERING_PCT = 60.0


@dataclass(frozen=True)
class ManualLimits:
    max_throttle_pct: float = MANUAL_MAX_THROTTLE_PCT
    max_steering_pct: float = MANUAL_MAX_STEERING_PCT
    ramp_rate_pct_per_s: float = 120.0
    command_timeout_s: float = 1.0
    loop_hz: float = 20.0

    def __post_init__(self) -> None:
        if not 0.0 < self.max_throttle_pct <= 100.0:
            raise ValueError("max_throttle_pct must be in (0, 100]")
        if not 0.0 < self.max_steering_pct <= 100.0:
            raise ValueError("max_steering_pct must be in (0, 100]")
        if self.ramp_rate_pct_per_s <= 0.0:
            raise ValueError("ramp_rate_pct_per_s must be > 0")
        if self.command_timeout_s <= 0.0:
            raise ValueError("command_timeout_s must be > 0")
        if self.loop_hz <= 0.0:
            raise ValueError("loop_hz must be > 0")


class ManualController:
    """A single-owner manual thrust loop.

    ``on_timeout`` is called once, from the controller thread, when a setpoint
    stops arriving. It must be cheap and must **not** call :meth:`stop` (that
    would join the calling thread); the controller has already zeroed thrust
    and marked itself inactive by the time it is invoked.
    """

    def __init__(
        self,
        thrusters: ThrusterInterface,
        limits: ManualLimits | None = None,
        *,
        on_timeout: Callable[[], None] | None = None,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._thrusters = thrusters
        self.limits = limits or ManualLimits()
        self._on_timeout = on_timeout
        self._now = now_fn

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False
        self._target_throttle = 0.0
        self._target_steering = 0.0
        self._throttle = 0.0
        self._steering = 0.0
        self._last_command_at = 0.0
        self._last_left = 0.0
        self._last_right = 0.0
        self._timed_out = False

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def timed_out(self) -> bool:
        with self._lock:
            return self._timed_out

    def start(self) -> None:
        with self._lock:
            if self._active:
                return
            self._active = True
            self._timed_out = False
            self._stop.clear()
            self._target_throttle = 0.0
            self._target_steering = 0.0
            self._throttle = 0.0
            self._steering = 0.0
            self._last_left = 0.0
            self._last_right = 0.0
            self._last_command_at = self._now()
        self._thrusters.enable()
        self._thread = threading.Thread(
            target=self._loop, name="usv-manual", daemon=True
        )
        self._thread.start()

    def stop(self, reason: str = "") -> None:
        """Zero thrust and leave manual control. Safe to call twice."""
        del reason  # kept in the signature so call sites can document why
        with self._lock:
            was_active = self._active
            self._active = False
            self._stop.set()
            thread = self._thread
            self._thread = None
            # The output is reported in telemetry even when inactive. Leaving
            # the last ramped values here would show a manual throttle that no
            # longer exists after the operator released control.
            self._throttle = 0.0
            self._steering = 0.0
            self._last_left = 0.0
            self._last_right = 0.0
        try:
            self._thrusters.stop()
        except Exception:  # noqa: BLE001 - stopping must never raise upward
            pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if was_active:
            self._set_thrust(0.0, 0.0)

    # ------------------------------------------------------------------ #
    # Setpoints
    # ------------------------------------------------------------------ #
    def set_command(self, throttle_pct: float, steering_pct: float) -> tuple[float, float]:
        """Apply a new bounded setpoint. Returns the clamped pair."""
        throttle = _clamp(
            float(throttle_pct), self.limits.max_throttle_pct
        )
        steering = _clamp(
            float(steering_pct), self.limits.max_steering_pct
        )
        with self._lock:
            self._target_throttle = throttle
            self._target_steering = steering
            self._last_command_at = self._now()
        return throttle, steering

    @property
    def command_age_s(self) -> float:
        with self._lock:
            return max(0.0, self._now() - self._last_command_at)

    @property
    def output(self) -> tuple[float, float, float, float]:
        """``(throttle, steering, left, right)``, all in percent."""
        with self._lock:
            return (
                self._throttle,
                self._steering,
                self._last_left,
                self._last_right,
            )

    # ------------------------------------------------------------------ #
    # Loop
    # ------------------------------------------------------------------ #
    def _loop(self) -> None:
        period = 1.0 / self.limits.loop_hz
        step = self.limits.ramp_rate_pct_per_s * period
        while not self._stop.wait(period):
            with self._lock:
                if not self._active:
                    return
                age = self._now() - self._last_command_at
                if age > self.limits.command_timeout_s:
                    self._active = False
                    self._timed_out = True
                    target_throttle = 0.0
                    target_steering = 0.0
                    timed_out = True
                else:
                    target_throttle = self._target_throttle
                    target_steering = self._target_steering
                    timed_out = False

                self._throttle = _approach(self._throttle, target_throttle, step)
                self._steering = _approach(self._steering, target_steering, step)
                left, right = differential_mix(self._throttle, self._steering)
                self._last_left = left
                self._last_right = right

            if timed_out:
                try:
                    self._thrusters.stop()
                except Exception:  # noqa: BLE001
                    pass
                self._set_thrust(0.0, 0.0)
                if self._on_timeout is not None:
                    try:
                        self._on_timeout()
                    except Exception:  # noqa: BLE001 - callback is advisory
                        pass
                return

            self._set_thrust(left, right)

    def _set_thrust(self, left: float, right: float) -> None:
        try:
            self._thrusters.set_thrust(left, right)
        except Exception:  # noqa: BLE001 - a dead thruster must stop the loop
            with self._lock:
                self._active = False
            self._stop.set()


def _clamp(value: float, limit: float) -> float:
    return max(-limit, min(limit, value))


def _approach(current: float, target: float, step: float) -> float:
    if target > current:
        return min(target, current + step)
    return max(target, current - step)


__all__ = [
    "MANUAL_MAX_STEERING_PCT",
    "MANUAL_MAX_THROTTLE_PCT",
    "ManualController",
    "ManualLimits",
]
