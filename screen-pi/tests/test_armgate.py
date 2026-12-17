"""Tests for the arming interlock.

Every test here is about a gesture that *should not* complete, because that is
the whole job. The tests that a completed arm works are almost incidental.

Time is driven by :class:`kiosk.inputmap.Clock`, never by sleeping. A test that
``time.sleep(1.5)`` to verify a 1.5 s hold is a test that takes 1.5 s to verify
a 1.5 s hold, is flaky on a loaded CI box, and cannot distinguish "held long
enough" from "the scheduler was slow".
"""

from __future__ import annotations

import pytest
from kiosk.armgate import (
    BLOCK_PRIORITY,
    ArmBlock,
    ArmGate,
    ArmPhase,
)


@pytest.fixture
def clock():
    from kiosk.inputmap import Clock

    return Clock()


def make_gate(clock, **kwargs):
    kwargs.setdefault("arm_hold_ms", 1500)
    kwargs.setdefault("countdown_s", 3.0)
    return ArmGate(clock=clock.now, **kwargs)


def arm_through(gate, clock, hold_s=1.6, step=0.1):
    """Press, hold, and let the countdown run out.

    The gate *latches* in ARMED when it fires; releasing it back to IDLE is
    the supervisor's job, once the command has actually been sent. So a helper
    that wants the machine reusable calls :meth:`ArmGate.disarm` afterwards.

    Both the hold *and* the countdown are run out, so the helper works for a
    gate with a countdown and for one without.
    """
    gate.press()
    clock.advance(0.01)
    gate.tick()
    before = gate.fire_count
    # 3x the requested hold plus a generous countdown, so the loop cannot
    # silently stop early and report a false "did not arm".
    for _ in range(int((hold_s * 3 + 31.0) / step) + 4):
        clock.advance(step)
        gate.tick()
        if gate.fire_count != before:
            return gate.status
    return gate.status


def arm_and_release(gate, clock, hold_s=1.6, step=0.1):
    """The full cycle including the release the supervisor performs."""
    status = arm_through(gate, clock, hold_s, step)
    gate.disarm()
    return status


# --------------------------------------------------------------------------- #
# The complete gesture
# --------------------------------------------------------------------------- #


def test_resting_state_is_idle_and_not_armed(clock):
    gate = make_gate(clock)
    assert gate.status.phase is ArmPhase.IDLE
    assert gate.armed is False
    assert gate.fire_count == 0


def test_a_held_arm_gesture_arms(clock):
    gate = make_gate(clock)
    arm_through(gate, clock)
    assert gate.fire_count == 1
    # Latched, because the START command has not been confirmed yet. The
    # supervisor releases it once the send is done.
    assert gate.armed is True
    gate.disarm()
    assert gate.armed is False
    assert gate.status.phase is ArmPhase.IDLE


def test_fire_callback_is_called_exactly_once(clock):
    fired: list[int] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=0.0,
        clock=clock.now,
        on_fire=lambda: fired.append(1),
    )
    arm_through(gate, clock, hold_s=1.2)
    assert len(fired) == 1


def test_a_fire_callback_may_call_back_into_the_gate(clock):
    """The regression test for a deadlock that froze the whole kiosk.

    ``on_fire`` used to be invoked from ``_fire_locked`` with the gate's own
    lock held. The supervisor's callback comes straight back in to disarm, and
    ``threading.Lock`` is not reentrant, so any arm that reached the end of its
    countdown deadlocked the calling thread forever. Because the countdown
    fires *by itself*, that was every arm on the shipped default
    configuration — the kiosk froze the moment the operator armed.

    If this test hangs rather than fails, the bug is back.
    """
    seen: list[str] = []

    def on_fire() -> None:
        # Re-entrant by design: read the gate, then disarm it, exactly as the
        # supervisor does.
        seen.append(gate.status.phase.value)
        gate.disarm()

    gate = ArmGate(arm_hold_ms=1000, countdown_s=0.0, clock=clock.now, on_fire=on_fire)
    arm_through(gate, clock, hold_s=1.2)
    assert seen == ["ARMED"]
    assert gate.status.phase.value == "IDLE"


def test_a_countdown_expiry_may_disarm_from_the_callback(clock):
    """The same property on the path that actually shipped: the countdown
    reaching zero fires from inside ``tick()``."""
    seen: list[str] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=2.0,
        clock=clock.now,
        on_fire=lambda: (seen.append("fired"), gate.disarm()),
    )
    gate.press()
    for _ in range(20):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase.value == "READY"
    for _ in range(40):
        clock.advance(0.1)
        gate.tick()
    assert seen == ["fired"]
    assert gate.status.phase.value == "IDLE"
    assert gate.fire_count == 1


def test_a_block_callback_may_re_enter_too(clock):
    """Same contract for ``on_block``, which is notified through the same
    mechanism for the same reason."""
    seen: list[str] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=0.0,
        clock=clock.now,
        on_block=lambda block, advice: seen.append(
            f"{block}:{gate.status.phase.value}"
        ),
    )
    gate.set_blocks(ArmBlock.NO_LINK.value)
    gate.press()
    assert seen == [f"{ArmBlock.NO_LINK.value}:BLOCKED"]


def test_a_safety_stop_overtakes_a_fire_that_is_about_to_be_delivered(clock):
    """A HOLD landing in the instant between the countdown firing and its
    notification reaching the caller must cancel the arm.

    The window is narrow and only another thread can be in it, so this drives
    the two halves directly rather than trying to win a race with timing: first
    the state is put in the post-fire, pre-notify state that the gap leaves
    behind, then the safety stop arrives, and only then is the notification
    delivered.
    """
    fired: list[int] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=0.0,
        clock=clock.now,
        on_fire=lambda: fired.append(1),
    )
    gate.press()
    clock.advance(0.01)
    gate.tick()  # starts measuring the hold
    clock.advance(1.1)
    with gate._lock:
        gate._tick_locked()
    assert gate._fire_pending
    assert fired == []
    assert gate.status.phase.value == "ARMED"

    # The operator hits HOLD in that gap.
    gate.disengage("HOLD")
    gate._notify_pending()

    assert fired == [], "a HOLD was overtaken by an arm"
    assert gate.status.phase.value == "IDLE"


def test_a_hold_does_not_un_arm_a_boat_that_was_already_told_to_go(clock):
    """The other half of the contract, and the reason ``disengage`` leaves
    ARMED alone: once the start has been announced, ending it is a command to
    the boat, not a thing the screen may do by forgetting to arm."""
    fired: list[int] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=0.0,
        clock=clock.now,
        on_fire=lambda: fired.append(1),
    )
    arm_through(gate, clock, hold_s=1.2)
    assert fired == [1]
    assert gate.status.phase.value == "ARMED"
    gate.disengage("HOLD")
    assert gate.status.phase.value == "ARMED"
    assert gate.stats().fires == 1


def test_a_disarm_does_not_leave_a_stale_block_advice_behind(clock):
    """A cleared block must not keep showing its advice, or the operator is
    told to fix something that is already fixed."""
    gate = ArmGate(
        arm_hold_ms=1000, countdown_s=0.0, clock=clock.now, on_block=lambda b, a: None
    )
    gate.set_blocks(ArmBlock.NO_LINK.value)
    gate.press()
    assert gate.status.block_advice
    gate.set_blocks()
    gate.disarm()
    assert gate.status.block_advice == ""
    assert gate.status.block == ""


def test_countdown_gives_the_operator_a_window_to_cancel(clock):
    """The countdown is a real window, and the state is visible during it."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=3.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    status = gate.status
    assert status.phase is ArmPhase.READY
    assert 0.0 < status.countdown_remaining_s <= 3.0
    assert status.can_start()
    assert "ARM IN" in status.button_label()


def test_pressing_start_early_beats_the_countdown(clock):
    """An operator who is sure should not have to wait out a delay."""
    fired: list[int] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=10.0,
        clock=clock.now,
        on_fire=lambda: fired.append(1),
    )
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase is ArmPhase.READY
    gate.confirm()
    assert len(fired) == 1
    assert gate.status.phase is ArmPhase.ARMED


def test_zero_countdown_fires_the_instant_the_hold_completes(clock):
    """`arm_countdown_s: 0` in the config means exactly this: no READY window
    at all, straight from the completed hold to START."""
    fired: list[int] = []
    gate = ArmGate(
        arm_hold_ms=1000,
        countdown_s=0.0,
        clock=clock.now,
        on_fire=lambda: fired.append(1),
    )
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
        if fired:
            break
    assert len(fired) == 1
    assert gate.stats().blocks == 0


# --------------------------------------------------------------------------- #
# Gestures that must not complete
# --------------------------------------------------------------------------- #


def test_a_tap_does_not_arm(clock):
    """The single most important test in the file."""
    gate = make_gate(clock, arm_hold_ms=1500, countdown_s=3.0)
    gate.press()
    clock.advance(0.05)
    gate.tick()
    gate.release()
    for _ in range(30):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.IDLE


def test_a_hold_one_tick_short_does_not_arm(clock):
    """Just under the threshold must not arm. A hold that completes 'roughly
    on time' is exactly the defect that this whole module exists to prevent."""
    gate = make_gate(clock, arm_hold_ms=1500, countdown_s=0.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(14):  # 1.4 s
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.ARMING


def test_hold_progress_is_monotonic_and_reaches_one(clock):
    """The UI draws this as a filling arc, so the operator can see the gesture
    registering. A delay with no feedback reads as a broken button."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=0.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    seen: list[float] = []
    for _ in range(11):
        clock.advance(0.1)
        status = gate.tick()
        if status.phase is not ArmPhase.ARMING:
            break
        seen.append(status.hold_progress)
    assert len(seen) >= 5, "the hold completed far sooner than arm_hold_ms"
    assert seen == sorted(seen), "hold progress went backwards"
    assert seen[0] < 1.0
    assert seen[-1] > 0.5


def test_releasing_during_the_countdown_does_not_cancel(clock):
    """The hold has completed; lifting the control must not eat the countdown.

    The stated gesture is a 1.5 s hold followed by a visible 3 s countdown.
    If release cancelled READY the operator would have to hold for the full
    4.5 s, which is not the documented workflow. HOLD/ABORT still cancel it.
    """
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=10.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase is ArmPhase.READY
    gate.release()
    assert gate.status.phase is ArmPhase.READY
    assert gate.cancel_count == 0
    for _ in range(101):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 1
    assert gate.status.phase is ArmPhase.ARMED


def test_a_safety_control_cancels_the_countdown(clock):
    """Releasing no longer cancels, so the explicit stop paths must."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=10.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase is ArmPhase.READY
    gate.disengage("HOLD pressed")
    assert gate.status.phase is ArmPhase.IDLE
    for _ in range(20):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0


def test_arming_is_one_shot_even_if_the_button_is_never_released(clock):
    """Holding the control down must not produce a stream of arms."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=0.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(100):  # ten seconds of holding
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 1


def test_an_abandoned_press_does_not_arm_later(clock):
    """If the UI wedges mid-gesture, the gate must not sit half-armed waiting
    for a tick that is never coming — and must not fire when one finally
    arrives."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=0.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    clock.advance(10.0)  # the UI stops ticking entirely
    gate.tick()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.IDLE


def test_pressing_while_armed_does_nothing(clock):
    """A second press is almost certainly a mis-touch on a display that still
    shows an ARM button."""
    gate = ArmGate(arm_hold_ms=1000, countdown_s=0.0, clock=clock.now)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 1
    # Re-latch ARMED by hand to model the window before the send completes.
    gate._phase = ArmPhase.ARMED
    status = gate.press()
    assert status.phase is ArmPhase.ARMED
    assert gate.fire_count == 1


# --------------------------------------------------------------------------- #
# Blocking
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("block", [b.value for b in ArmBlock])
def test_every_block_prevents_arming(clock, block):
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=0.0)
    gate.set_blocks(block)
    status = gate.press()
    assert status.phase is ArmPhase.BLOCKED
    assert status.block == block
    for _ in range(20):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0


def test_a_block_is_checked_again_when_the_hold_completes(clock):
    """A link that dies during a 1.5 s hold must be caught at the moment of
    firing, not at the moment of pressing."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=0.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(3):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase is ArmPhase.ARMING
    gate.set_blocks(ArmBlock.NO_LINK.value)  # link drops mid-hold
    for _ in range(20):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.BLOCKED


def test_a_block_is_checked_again_at_confirm(clock):
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=10.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase is ArmPhase.READY
    gate.set_blocks(ArmBlock.LINK_MARGIN.value)
    gate.confirm()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.BLOCKED


def test_clearing_the_blocks_allows_arming_again(clock):
    """Blocking must be recoverable, or a single radio dropout would need a
    reboot to clear."""
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=0.0)
    gate.set_blocks(ArmBlock.NO_LINK.value)
    gate.press()
    assert gate.status.phase is ArmPhase.BLOCKED
    gate.set_blocks()
    arm_through(gate, clock, hold_s=1.2)
    assert gate.fire_count == 1


def test_the_most_fundamental_block_is_the_one_reported(clock):
    """The operator is told about the missing link, not the mission they have
    not uploaded yet, because the link explains the other."""
    gate = make_gate(clock)
    gate.set_blocks(
        ArmBlock.NO_MISSION.value, ArmBlock.NO_LINK.value, ArmBlock.ALARM.value
    )
    status = gate.press()
    assert status.block == ArmBlock.NO_LINK.value
    assert BLOCK_PRIORITY[0] == ArmBlock.NO_LINK.value


def test_block_advice_is_written_for_the_operator(clock):
    """Every block must have a phrase that says what to do, not what a field is
    called. An enum name shown to an operator is a bug."""
    gate = make_gate(clock)
    for block in ArmBlock:
        gate.set_blocks(block.value)
        status = gate.press()
        assert status.block_advice
        assert status.block_advice != block.value
        assert status.block_advice[0].isupper()
        gate.release()


def test_unknown_block_is_rejected(clock):
    """A typo in a block name must not silently disable a block."""
    gate = make_gate(clock)
    with pytest.raises(ValueError, match="unknown arm block"):
        gate.set_blocks("NO_LINk")


def test_blocks_are_counted_for_the_log(clock):
    gate = make_gate(clock)
    gate.set_blocks(ArmBlock.NO_LINK.value)
    gate.press()
    gate.release()
    gate.set_blocks(ArmBlock.ALARM.value)
    gate.press()
    stats = gate.stats()
    assert stats.blocks == 2
    assert stats.block_reasons[ArmBlock.NO_LINK.value] == 1
    assert stats.block_reasons[ArmBlock.ALARM.value] == 1


# --------------------------------------------------------------------------- #
# Safety events
# --------------------------------------------------------------------------- #


def test_a_hold_button_disengages_a_half_made_gesture(clock):
    """The operator grabs HOLD, so the arm they were also holding must not
    complete."""
    gate = make_gate(clock, arm_hold_ms=1500, countdown_s=0.0)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(5):
        clock.advance(0.1)
        gate.tick()
    assert gate.status.phase is ArmPhase.ARMING
    gate.disengage("HOLD pressed")
    for _ in range(30):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.IDLE


def test_disengage_does_not_clear_an_armed_boat(clock):
    """Once the boat is armed, un-arming is a command to the boat. The screen's
    job is to have said stop, not to unilaterally disarm."""
    gate = ArmGate(arm_hold_ms=1000, countdown_s=0.0, clock=clock.now)
    gate.press()
    clock.advance(0.01)
    gate.tick()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 1
    gate._phase = ArmPhase.ARMED
    status = gate.disengage("link lost")
    assert status.phase is ArmPhase.ARMED


def test_disarm_returns_to_idle(clock):
    gate = ArmGate(arm_hold_ms=1000, countdown_s=0.0, clock=clock.now)
    gate._phase = ArmPhase.ARMED
    assert gate.disarm().phase is ArmPhase.IDLE
    assert gate.armed is False


# --------------------------------------------------------------------------- #
# Construction and the disabled case
# --------------------------------------------------------------------------- #


def test_a_disabled_gate_never_arms(clock):
    """`require_two_step_arm: false` with physical buttons. The buttons then
    send START directly, so the gate is inert — and must be provably inert."""
    gate = ArmGate(arm_hold_ms=1000, countdown_s=0.0, enabled=False, clock=clock.now)
    gate.press()
    for _ in range(20):
        clock.advance(0.1)
        gate.tick()
    assert gate.fire_count == 0
    assert gate.status.phase is ArmPhase.IDLE


def test_a_zero_hold_arms_immediately(clock):
    """Not reachable from config (arm_hold_ms has a 600 ms floor) but the class
    must not divide by zero, and must not sit waiting for a tick."""
    gate = ArmGate(arm_hold_ms=0, countdown_s=0.0, clock=clock.now)
    gate.press()
    clock.advance(0.01)
    status = gate.tick()
    assert gate.fire_count == 1
    assert status.phase is ArmPhase.ARMED


@pytest.mark.parametrize("kwargs", [{"arm_hold_ms": -1}, {"countdown_s": -1.0}])
def test_negative_durations_are_refused(kwargs):
    with pytest.raises(ValueError):
        ArmGate(**kwargs)


def test_mission_id_is_carried_for_display(clock):
    gate = make_gate(clock)
    gate.set_mission("survey-2026-09-28T14-03")
    assert gate.status.mission_id == "survey-2026-09-28T14-03"


def test_button_label_reflects_the_phase(clock):
    gate = make_gate(clock, arm_hold_ms=1000, countdown_s=5.0)
    assert gate.status.button_label() == "HOLD TO ARM"
    gate.press()
    clock.advance(0.01)
    assert "HOLD TO ARM..." in gate.status.button_label()
    for _ in range(12):
        clock.advance(0.1)
        gate.tick()
    assert "ARM IN" in gate.status.button_label()
    gate.disengage()
    assert gate.status.button_label() == "HOLD TO ARM"
