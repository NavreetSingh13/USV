"""Tests for bounded attended manual control.

These are safety tests, not driving tests. The properties that matter are the
ones that keep a manual takeover recoverable:

* the operator's request is clamped to the configured envelope;
* entering and leaving manual control zeroes thrust;
* the output ramps rather than stepping from full ahead to full astern;
* a setpoint stream that stops leaves the boat stopped, never driving on the
  last value.
"""

from __future__ import annotations

import time

import pytest
from usv.control.manual import (
    MANUAL_MAX_STEERING_PCT,
    MANUAL_MAX_THROTTLE_PCT,
    ManualController,
    ManualLimits,
)


class RecordingThrusters:
    """A thruster interface that records instead of driving."""

    def __init__(self) -> None:
        self.enabled = 0
        self.disabled = 0
        self.stops = 0
        self.commands: list[tuple[float, float]] = []

    def enable(self) -> None:
        self.enabled += 1

    def disable(self) -> None:
        self.disabled += 1

    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        self.commands.append((left_pct, right_pct))

    def stop(self) -> None:
        self.stops += 1

    def is_healthy(self) -> bool:
        return True


def _wait_until(predicate, timeout_s: float = 2.0) -> bool:
    """Poll a predicate with a hard deadline.

    The controller owns its own thread, so the alternative to polling is
    sleeping for an arbitrary duration. A deadline makes a failure a failed
    assertion rather than a hung test.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #


def test_default_limits_are_the_documented_hard_ceiling():
    limits = ManualLimits()
    assert limits.max_throttle_pct == MANUAL_MAX_THROTTLE_PCT
    assert limits.max_steering_pct == MANUAL_MAX_STEERING_PCT


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_throttle_pct": 0.0},
        {"max_throttle_pct": -1.0},
        {"max_throttle_pct": 100.1},
        {"max_steering_pct": 0.0},
        {"max_steering_pct": 101.0},
        {"ramp_rate_pct_per_s": 0.0},
        {"command_timeout_s": 0.0},
        {"loop_hz": 0.0},
    ],
)
def test_invalid_limits_are_rejected_at_construction(kwargs):
    with pytest.raises(ValueError):
        ManualLimits(**kwargs)


# --------------------------------------------------------------------------- #
# Setpoint clamping
# --------------------------------------------------------------------------- #


def test_setpoint_is_clamped_to_the_configured_envelope():
    thrusters = RecordingThrusters()
    controller = ManualController(
        thrusters,
        ManualLimits(max_throttle_pct=30.0, max_steering_pct=20.0),
    )
    try:
        assert controller.set_command(100.0, -100.0) == (30.0, -20.0)
        assert controller.set_command(-100.0, 100.0) == (-30.0, 20.0)
    finally:
        controller.stop()


def test_setpoint_inside_the_envelope_is_unchanged():
    controller = ManualController(RecordingThrusters())
    try:
        assert controller.set_command(12.5, -7.5) == (12.5, -7.5)
    finally:
        controller.stop()


# --------------------------------------------------------------------------- #
# Entering and leaving
# --------------------------------------------------------------------------- #


def test_start_enables_the_thrusters_and_starts_stopped():
    thrusters = RecordingThrusters()
    controller = ManualController(thrusters)
    try:
        controller.start()
        assert controller.active
        assert thrusters.enabled == 1
        # Even with no setpoint sent, the first output is a stop. A manual
        # takeover must not inherit the last autonomous throttle.
        assert _wait_until(lambda: bool(thrusters.commands))
        assert thrusters.commands[0] == (0.0, 0.0)
    finally:
        controller.stop()


def test_stop_zeroes_thrust_and_leaves_manual_control():
    thrusters = RecordingThrusters()
    controller = ManualController(thrusters)
    controller.start()
    controller.set_command(40.0, 10.0)
    assert _wait_until(lambda: controller.output[0] > 0.0)

    controller.stop("operator released control")

    assert not controller.active
    assert thrusters.stops >= 1
    assert thrusters.commands[-1] == (0.0, 0.0)
    assert controller.output[:2] == (0.0, 0.0)


def test_stop_is_idempotent():
    controller = ManualController(RecordingThrusters())
    controller.start()
    controller.stop()
    controller.stop()  # must not raise or deadlock


def test_setpoint_after_stop_does_not_restart_the_loop():
    thrusters = RecordingThrusters()
    controller = ManualController(thrusters)
    controller.start()
    controller.stop()
    before = len(thrusters.commands)

    controller.set_command(50.0, 0.0)
    time.sleep(0.05)

    assert not controller.active
    assert len(thrusters.commands) == before


# --------------------------------------------------------------------------- #
# Ramp and timeout
# --------------------------------------------------------------------------- #


def test_output_ramps_toward_the_target_instead_of_stepping():
    """A full-ahead to full-astern step would shock the drivetrain and could
    swamp the boat. The output must move at the configured rate."""
    thrusters = RecordingThrusters()
    limits = ManualLimits(
        max_throttle_pct=60.0,
        ramp_rate_pct_per_s=100.0,
        loop_hz=50.0,
        command_timeout_s=5.0,
    )
    controller = ManualController(thrusters, limits)
    try:
        controller.start()
        controller.set_command(60.0, 0.0)
        # 100 %/s at 50 Hz is 2 % per tick, so the target is 30 ticks away.
        assert _wait_until(lambda: controller.output[0] > 0.0)
        assert controller.output[0] < 60.0, "the setpoint was applied instantly"
        assert _wait_until(lambda: controller.output[0] >= 59.0)
        assert controller.output[0] <= 60.0
    finally:
        controller.stop()


def test_a_stopped_setpoint_stream_fails_stopped():
    """The whole point of the timeout: no fresh setpoint means no thrust."""
    thrusters = RecordingThrusters()
    timed_out: list[bool] = []
    limits = ManualLimits(
        command_timeout_s=0.02,
        loop_hz=100.0,
        ramp_rate_pct_per_s=10_000.0,
    )
    controller = ManualController(
        thrusters, limits, on_timeout=lambda: timed_out.append(True)
    )
    controller.start()
    controller.set_command(50.0, 0.0)

    assert _wait_until(lambda: controller.timed_out)
    assert not controller.active
    assert timed_out == [True]
    assert thrusters.commands[-1] == (0.0, 0.0)
    assert thrusters.stops >= 1
    assert controller.output[:2] == (0.0, 0.0)


def test_fresh_setpoints_keep_the_controller_alive():
    thrusters = RecordingThrusters()
    limits = ManualLimits(command_timeout_s=0.2, loop_hz=50.0)
    controller = ManualController(thrusters, limits)
    try:
        controller.start()
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            controller.set_command(20.0, 0.0)
            time.sleep(0.02)
        assert controller.active
        assert not controller.timed_out
    finally:
        controller.stop()


def test_command_age_tracks_the_last_setpoint():
    controller = ManualController(RecordingThrusters())
    try:
        controller.start()
        assert controller.command_age_s >= 0.0
        controller.set_command(1.0, 0.0)
        assert controller.command_age_s < 1.0
    finally:
        controller.stop()
