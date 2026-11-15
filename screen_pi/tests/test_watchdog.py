"""Tests for the UI liveness watchdog and the restart policy.

The scenario driving every one of these is the one a try/except cannot catch:
the UI thread stops running but nothing raises. The boat's last position stays
on screen, frozen, looking exactly like a boat that has stopped. So the tests
are about *detecting* that, and about not thrashing once it is detected.
"""

from __future__ import annotations

import pytest
from kiosk.watchdog import (
    Heartbeat,
    LivenessState,
    LivenessWatchdog,
    RestartPolicy,
)


@pytest.fixture
def clock():
    from kiosk.inputmap import Clock

    return Clock()


@pytest.fixture
def beating(clock):
    """A heartbeat that is alive, with a helper to freeze it."""
    hb = Heartbeat(clock=clock.now)

    def beat(every=0.2):
        for _ in range(10):
            clock.advance(every)
            hb.beat()

    def freeze(seconds):
        clock.advance(seconds)

    hb.freeze = freeze  # type: ignore[attr-defined]
    hb.beat_now = hb.beat  # type: ignore[attr-defined]
    hb.beat_while = beat  # type: ignore[attr-defined]
    return hb


def make_watchdog(hb, clock, **kwargs):
    kwargs.setdefault("timeout_s", 8.0)
    kwargs.setdefault("restart_max", 5)
    kwargs.setdefault("window_s", 300.0)
    return LivenessWatchdog(hb, clock=clock.now, **kwargs)


# --------------------------------------------------------------------------- #
# Healthy
# --------------------------------------------------------------------------- #


def test_a_beating_ui_is_ok(clock, beating):
    wd = make_watchdog(beating, clock)
    beating.beat_while()
    status = wd.check()
    assert status.state is LivenessState.OK
    assert status.healthy
    assert status.last_beat_age_s < 1.0
    assert status.reason == ""


def test_heartbeat_counts_beats(clock, beating):
    for _ in range(4):
        clock.advance(0.2)
        beating.beat()
    assert beating.beats == 4


def test_ok_rows_are_readable(clock, beating):
    wd = make_watchdog(beating, clock)
    beating.beat_while()
    labels = dict(wd.check().rows())
    assert labels["UI liveness"] == "OK"
    assert "Restarts in window" in labels


# --------------------------------------------------------------------------- #
# Freezing
# --------------------------------------------------------------------------- #


def test_a_frozen_ui_becomes_late_then_stalled(clock, beating):
    """LATE before STALLED, so a single slow frame is not treated as a
    freeze — a video decode that deschedules the UI thread for 2 s is not an
    emergency.

    ``beating()`` ends with a beat, so each ``freeze`` is measured from the
    most recent frame, not cumulatively.
    """
    wd = make_watchdog(beating, clock, timeout_s=8.0)
    beating.beat_while()
    beating.freeze(3.0)
    assert wd.check().state is LivenessState.OK, "3 s is inside an 8 s budget"
    beating.freeze(9.0)
    assert wd.check().state is LivenessState.LATE
    wd.check()  # second consecutive stalled poll
    assert wd.status.state is LivenessState.STALLED


def test_stall_needs_consecutive_polls(clock, beating):
    """A single missed sample is a hiccup, not a freeze."""
    wd = make_watchdog(beating, clock, timeout_s=2.0)
    beating.beat_while()
    beating.freeze(5.0)
    assert wd.check().state is LivenessState.LATE
    assert wd.check().state is LivenessState.STALLED


def test_the_window_expires(clock, beating):
    """Five restarts over ten minutes is a kiosk that recovered. Five in five
    minutes is a crash loop. The window is what tells them apart."""
    wd = make_watchdog(beating, clock, timeout_s=2.0, restart_max=2, window_s=60.0)
    wd.record_restart()
    wd.record_restart()
    assert wd.budget_exhausted
    clock.advance(61.0)
    assert wd.restarts_in_window == 0
    assert not wd.budget_exhausted
    assert wd.record_restart() == 1


def test_restarts_are_counted_and_bounded(clock, beating):
    wd = make_watchdog(beating, clock, timeout_s=2.0, restart_max=3, window_s=300.0)
    for i in range(1, 4):
        assert wd.record_restart() == i
    assert wd.budget_exhausted


def test_stall_reason_names_the_number(clock, beating):
    wd = make_watchdog(beating, clock, timeout_s=2.0)
    beating.beat_while()
    beating.freeze(5.0)
    wd.check()
    status = wd.check()
    assert "no frame drawn" in status.reason
    assert "5 s" in status.reason
    assert "not showing live boat state" in status.reason


def test_stall_callback_fires_once_not_once_per_poll(clock, beating):
    """A UI that is down for a minute produces 120 polls and must produce one
    message, or the event log becomes useless exactly when it is needed."""
    calls: list[str] = []
    hb = beating
    wd = make_watchdog(
        hb, clock, timeout_s=2.0, on_stall=lambda reason, s: calls.append(reason)
    )
    hb.beat_while()
    hb.freeze(5.0)
    for _ in range(50):
        clock.advance(0.5)
        wd.check()
    assert len(calls) == 1


def test_recovery_rearms_the_stall_notification(clock, beating):
    """Freeze, recover, freeze again: the operator must be told both times."""
    calls: list[str] = []
    hb = beating
    wd = make_watchdog(
        hb, clock, timeout_s=2.0, on_stall=lambda reason, s: calls.append(reason)
    )
    hb.beat_while()
    for _ in range(2):
        hb.freeze(5.0)
        wd.check()
        wd.check()  # two consecutive stalled polls
        hb.beat_now()
        wd.check()  # recovered
    hb.freeze(5.0)
    for _ in range(3):
        wd.check()
    # Twice from the loop, once from the final freeze.
    assert len(calls) == 3


def test_a_beat_restores_ok(clock, beating):
    wd = make_watchdog(beating, clock, timeout_s=2.0)
    beating.beat_while()
    beating.freeze(5.0)
    wd.check()
    wd.check()
    assert wd.status.state is LivenessState.STALLED
    beating.beat_now()
    assert wd.check().state is LivenessState.OK


# --------------------------------------------------------------------------- #
# Restart budget
# --------------------------------------------------------------------------- #


def test_exhausted_budget_refuses_to_restart_again(clock, beating):
    """A crash loop that respawns forever is how a boat ends up supervised by a
    box that is not running, with a UI that looks fine because systemd
    restarted it so fast nobody noticed."""
    exhausted: list[str] = []
    wd = make_watchdog(
        beating,
        clock,
        timeout_s=2.0,
        restart_max=2,
        window_s=300.0,
        on_budget_exhausted=exhausted.append,
    )
    beating.beat_while()
    wd.record_restart()
    wd.record_restart()
    beating.freeze(5.0)
    for _ in range(4):
        wd.check()
    assert wd.status.state is LivenessState.BUDGET_EXHAUSTED
    assert len(exhausted) == 1
    assert "stopping so the failure is visible" in exhausted[0]
    assert "not showing live boat state" in exhausted[0]


def test_zero_restarts_means_no_self_healing_at_all(clock, beating):
    """`ui_restart_max: 0` is a legitimate choice for a kiosk where restarting
    might be worse than staying visibly broken. It must still be loud."""
    wd = make_watchdog(beating, clock, timeout_s=2.0, restart_max=0)
    beating.beat_while()
    beating.freeze(5.0)
    for _ in range(3):
        wd.check()
    assert wd.status.state is LivenessState.BUDGET_EXHAUSTED
    assert "restarts are disabled" in wd.status.reason


# --------------------------------------------------------------------------- #
# Restart policy
# --------------------------------------------------------------------------- #


def test_policy_does_not_restart_a_healthy_ui(clock, beating):
    wd = make_watchdog(beating, clock, timeout_s=2.0)
    beating.beat_while()
    policy = RestartPolicy(wd, backoff_s=3.0)
    decision = policy.decide(wd.check())
    assert not decision.should_restart
    assert decision.reason == ""


def test_policy_backs_off_between_attempts(clock, beating):
    """A transient stall must not cause thrashing; a genuine crash must not
    leave the operator staring at a dead screen for a minute."""
    wd = make_watchdog(beating, clock, timeout_s=2.0, restart_max=10)
    policy = RestartPolicy(wd, backoff_s=3.0)
    waits = []
    for i in range(6):
        stalled = type(wd.status)(
            state=LivenessState.STALLED,
            last_beat_age_s=30.0,
            beats=0,
            restarts=i,
            reason="no frame drawn for 30 s",
        )
        decision = policy.decide(stalled)
        assert decision.should_restart
        waits.append(decision.waited_s)
    assert waits == [3.0, 6.0, 9.0, 12.0, 15.0, 18.0]
    assert max(waits) <= 30.0


def test_policy_backoff_is_capped(clock, beating):
    wd = make_watchdog(beating, clock, timeout_s=2.0, restart_max=50)
    policy = RestartPolicy(wd, backoff_s=3.0)
    stalled = type(wd.status)(
        state=LivenessState.STALLED,
        last_beat_age_s=30.0,
        beats=0,
        restarts=99,
        reason="x",
    )
    assert policy.decide(stalled).waited_s == 30.0


def test_policy_refuses_when_the_budget_is_gone(clock, beating):
    wd = make_watchdog(beating, clock, timeout_s=2.0, restart_max=1)
    policy = RestartPolicy(wd, backoff_s=3.0)
    exhausted = type(wd.status)(
        state=LivenessState.BUDGET_EXHAUSTED,
        last_beat_age_s=30.0,
        beats=0,
        restarts=1,
        reason="budget gone",
    )
    decision = policy.decide(exhausted)
    assert not decision.should_restart
    assert "staying down so the failure is visible" in decision.reason


def test_negative_backoff_is_refused(clock, beating):
    wd = make_watchdog(beating, clock)
    with pytest.raises(ValueError, match="backoff_s"):
        RestartPolicy(wd, backoff_s=-1.0)


# --------------------------------------------------------------------------- #
# Construction
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_s": 0},
        {"timeout_s": -1},
        {"window_s": 0},
        {"restart_max": -1},
        {"timeout_s": 400, "window_s": 300},
    ],
)
def test_nonsensical_settings_are_refused(clock, beating, kwargs):
    """The last case matters: a watchdog slower than its own crash-loop window
    can never trip the budget, so the loop is unbounded."""
    with pytest.raises(ValueError):
        make_watchdog(beating, clock, **kwargs)


def test_the_heartbeat_uses_a_monotonic_timestamp_not_a_counter(clock, beating):
    """A counter that a wedged loop still increments is worthless. A timestamp
    cannot be advanced by a thread that is not running."""
    hb = Heartbeat(clock=clock.now)
    before = hb.last_beat
    clock.advance(10.0)
    assert hb.last_beat == before
    assert hb.beats == 0
