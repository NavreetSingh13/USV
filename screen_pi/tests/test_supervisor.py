"""Tests for the supervisor: the layer where the policy actually lives.

Everything below the supervisor is tested on its own. What is only visible
here is the set of *rules* about how the pieces interact, and almost all of
them are safety rules:

* a stop command is never gated, no matter what state the interlock is in;
* an ungated start command is still refused unless the arm really completed;
* a physical safety button cancels an arm gesture already in progress;
* an interlock the operator cannot clear is worse than no interlock, because
  they will find a way around it.

The fake link and fake app below let a single scenario be set up by writing
"the boat says X" rather than by running a boat.
"""

from __future__ import annotations

import pytest
from fakes import (
    FakeLink,
    ev,
    make_app,
    make_ready,
    panel_for,
)
from kiosk.config import ScreenConfig
from kiosk.inputmap import (
    Button,
    EventKind,
)
from kiosk.supervisor import (
    ALARM_WINDOW_S,
    SAFETY_COMMANDS,
    Supervisor,
)

# --------------------------------------------------------------------------- #
# The rule that matters most
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("command", ["ABORT", "HOLD", "RETURN_HOME", "PAUSE"])
def test_a_stop_command_is_never_gated(rig, command):
    """The boat is unreachable, there is no mission loaded. The operator
    presses stop. It must still be sent.

    An interlock that can withhold the stop command is not an interlock, it is
    the thing that sinks the boat.
    """
    rig.link.drop()
    rig.app.snapshot.mission_id = "-"
    rig._publish_blocks()
    assert rig.arm_status.phase.value != "READY", "precondition: arming is blocked"

    result = rig.send_safety(command)
    assert result.ok, f"{command} was gated: {result.detail}"
    assert command in rig.link.commands()


def test_every_stop_command_is_in_the_safety_set():
    """Guards the table itself. Adding a command to the app without adding it
    here would silently start gating it."""
    for name in ("ABORT", "HOLD", "RETURN_HOME", "PAUSE"):
        assert name in SAFETY_COMMANDS
    for name in ("START_MISSION", "LOAD_MISSION", "RESUME"):
        assert name not in SAFETY_COMMANDS


def test_a_nonsense_command_cannot_pose_as_a_safety_command(rig):
    result = rig.dispatch("ABORT_NOW")
    assert not result.ok
    assert "unknown command" in result.detail
    assert rig.link.commands() == []


def test_send_safety_refuses_to_bypass_with_a_start(rig):
    """The explicit bypass is a trapdoor, and it is labelled as one."""
    result = rig.send_safety("START_MISSION")
    assert not result.ok
    assert "not a safety command" in result.detail
    assert "START_MISSION" not in rig.link.commands()


# --------------------------------------------------------------------------- #
# The interlock
# --------------------------------------------------------------------------- #


def test_a_start_is_refused_before_the_gesture(rig):
    make_ready(rig)
    rig._publish_blocks()
    result = rig.dispatch("START_MISSION")
    assert not result.ok
    assert "hold the arm control" in result.detail
    assert "START_MISSION" not in rig.link.commands()


def test_a_complete_gesture_starts_the_mission(rig):
    make_ready(rig)
    rig._publish_blocks()
    assert rig.arm_status.phase.value == "IDLE", "nothing pressed yet"
    complete_gesture(rig, rig.screen)
    assert "START" in rig.link.commands(), "the gesture did not fire"


def test_the_countdown_fires_the_arm_without_deadlocking(rig):
    """The regression test for the most serious bug found in this layer.

    The gate used to invoke its ``on_fire`` callback while holding its own
    lock. The supervisor's callback comes straight back in and disarms, and
    ``threading.Lock`` is not reentrant — so every arm that reached the end of
    its countdown froze the UI thread forever, holding a boat that believed it
    was under supervision. On the shipped default of ``arm_countdown_s: 3.0``
    that is every single arm.
    """
    make_ready(rig)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.phase.value == "READY"
    assert rig.link.commands() == []
    # If this deadlocks, the test hangs rather than fails: that is the point.
    for _ in range(200):
        rig.vclock.advance(0.1)
        rig.arm.tick()
        if rig.arm.fire_count:
            break
    assert rig.arm.fire_count == 1
    assert "START" in rig.link.commands()


def test_the_callback_may_re_enter_the_gate(rig):
    """The general property behind the fix, stated directly: a callback is
    allowed to call back into the object that raised it."""
    from kiosk.armgate import ArmGate

    calls: list[str] = []
    gate = ArmGate(
        arm_hold_ms=100,
        countdown_s=0.0,
        clock=rig.vclock.now,
        on_fire=lambda: calls.append("fired"),
    )
    gate.press()
    for _ in range(5):
        rig.vclock.advance(0.05)
        gate.tick()
    assert calls == ["fired"]
    # And the re-entrant part: reading the gate from inside the callback.
    seen: list[str] = []
    gate2 = ArmGate(
        arm_hold_ms=100,
        countdown_s=0.0,
        clock=rig.vclock.now,
        on_fire=lambda: seen.append(gate2.status.phase.value),
    )
    gate2.press()
    for _ in range(5):
        rig.vclock.advance(0.05)
        gate2.tick()
    assert seen == ["ARMED"]


def test_a_completed_hold_opens_a_countdown_window(rig):
    """The hold completion parks in READY so the operator can press START
    early, tap CANCEL, or change their mind. It does not fire by itself."""
    make_ready(rig)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.phase.value == "READY"
    assert rig.arm_status.can_start()
    assert rig.arm_status.countdown_remaining_s > 0
    assert rig.link.commands() == [], "it fired instead of waiting"


def test_pressing_start_inside_the_countdown_fires_it(rig):
    make_ready(rig)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    result = rig.dispatch("START_MISSION")
    assert result.ok, result.detail
    assert "START" in rig.link.commands()


def test_cancelling_inside_the_countdown_sends_nothing(rig):
    """The window exists so the operator can change their mind. If CANCEL did
    not work, the countdown would be a three-second warning with no off switch."""
    make_ready(rig)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    rig.arm.disengage("operator cancelled")
    assert rig.arm_status.phase.value == "IDLE"
    for _ in range(60):
        rig.vclock.advance(0.1)
        rig.arm.tick()
    assert rig.link.commands() == []


def test_a_zero_countdown_fires_the_moment_the_hold_completes(instant_rig):
    make_ready(instant_rig)
    instant_rig._publish_blocks()
    complete_gesture(instant_rig, instant_rig.screen)
    assert "START" in instant_rig.link.commands()
    assert instant_rig.arm.fire_count == 1


def test_a_gesture_refuses_when_the_boat_is_unreachable(rig):
    """The block list is re-checked at the moment of firing, so a link that
    dies during the 1.5 s hold is caught then, not 1.5 s earlier."""
    make_ready(rig)
    rig._publish_blocks()
    rig.arm.press()
    for _ in range(6):
        rig.link.drop()
        rig._publish_blocks()
        rig.arm.tick()
        rig.vclock.advance(0.1)
    assert rig.link.commands() == []


def test_a_start_after_the_gate_has_been_disarmed_is_refused(rig):
    make_ready(rig)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    rig.arm.disengage("operator cancelled")
    result = rig.dispatch("START_MISSION")
    assert not result.ok


def test_a_start_before_the_gesture_names_the_hold_time(rig):
    """The refusal has to say what to do, not merely that it was refused."""
    make_ready(rig)
    rig._publish_blocks()
    result = rig.dispatch("START_MISSION")
    assert not result.ok
    assert f"{rig.screen.arm_hold_ms / 1000:.1f} s" in result.detail


def test_the_gesture_is_one_shot(rig):
    """A held button must not relaunch the boat every few seconds."""
    make_ready(rig)
    rig._publish_blocks()
    complete_gesture(rig, rig.screen)
    assert rig.link.commands().count("START") == 1
    for _ in range(60):
        rig.arm.tick()
        rig.vclock.advance(0.1)
    assert rig.link.commands().count("START") == 1


def test_the_two_step_arm_can_be_switched_off(rig, gs_config, tmp_path, events, clock):
    """A deliberate configuration for a supervised bench. When it is off, a
    plain dispatch starts the mission — the interlock must not linger as a
    check that refuses everything."""
    cfg = ScreenConfig(
        video_dir=str(tmp_path / "v"),
        event_log_dir=str(tmp_path / "l"),
        require_two_step_arm=False,
    )
    link = FakeLink()
    sup = Supervisor(
        gs_config,
        cfg,
        app=make_app(gs_config, events, clock, link=link),
        events=events,
        clock=clock.now,
    )
    sup.link = link
    make_ready(sup)
    sup._publish_blocks()
    result = sup.dispatch("START_MISSION")
    assert result.ok, result.detail
    assert "START" in sup.link.commands()


# --------------------------------------------------------------------------- #
# Physical buttons
# --------------------------------------------------------------------------- #


def test_the_abort_button_sends_abort(rig):
    rig.panel = panel_for(rig.screen, rig.vclock)
    rig._on_button(ev(Button.ABORT, EventKind.PRESS))
    results = rig.drain_pending()
    assert [r.command for r in results] == ["ABORT"]
    assert results[0].ok


def test_the_home_button_sends_return_home(rig):
    rig._on_button(ev(Button.RETURN_HOME, EventKind.PRESS))
    assert [r.command for r in rig.drain_pending()] == ["RETURN_HOME"]


def test_a_real_panel_delivers_events_into_the_supervisor(rig):
    """The wiring end to end, not the handler in isolation: a pin goes down,
    the debouncer fires, and the supervisor's callback is what reacts."""
    rig.panel = panel_for(rig.screen, rig.vclock)
    seen: list[str] = []
    rig.panel._on_event = lambda ev: (seen.append(ev.button.value), rig._on_button(ev))[
        1
    ]
    rig.panel.press(Button.ABORT)
    rig.panel.advance(0.06)
    assert seen == ["ABORT"]
    assert rig.link.commands() == [], "queued, not sent from the poll thread"
    assert [r.command for r in rig.drain_pending()] == ["ABORT"]


def test_a_start_button_feeds_the_interlock_not_the_boat(rig):
    rig._on_button(ev(Button.START, EventKind.PRESS))
    assert rig.drain_pending() == [], "START went straight out, bypassing the gesture"
    assert "START_MISSION" not in rig.link.commands()
    assert rig.arm_status.phase.value == "ARMING"


def test_letting_go_of_the_start_button_abandons_the_gesture(rig):
    """An operator who presses start, thinks better of it, and releases should
    not find the boat launching thirty seconds later."""
    rig._on_button(ev(Button.START, EventKind.PRESS))
    rig._on_button(ev(Button.START, EventKind.RELEASE, held_ms=300))
    for _ in range(40):
        rig.arm.tick()
        rig.vclock.advance(0.1)
    assert "START_MISSION" not in rig.link.commands()


def test_a_safety_button_cancels_an_arm_in_progress(rig, screen_config):
    """Half a gesture towards launching, then the operator hits ABORT. The
    interlock must not keep counting down to a launch afterwards."""
    make_ready(rig)
    rig._publish_blocks()
    rig._on_button(ev(Button.START, EventKind.PRESS))
    assert rig.arm_status.phase.value == "ARMING"
    rig._on_button(ev(Button.ABORT, EventKind.PRESS))
    rig.drain_pending()
    for _ in range(int(screen_config.arm_hold_ms / 100) + 6):
        rig.arm.tick()
        rig.vclock.advance(0.1)
    assert rig.link.commands() == ["ABORT"], f"unexpected: {rig.link.commands()}"


def test_a_release_event_does_not_send_anything(rig):
    rig._on_button(ev(Button.ABORT, EventKind.RELEASE, held_ms=900))
    assert rig.drain_pending() == []
    assert rig.link.commands() == []


def test_the_button_thread_only_ever_queues(rig):
    """The console's command methods are not thread-safe and the UI reads the
    same state five times a second, so the button thread must not send."""
    rig._on_button(ev(Button.ABORT, EventKind.PRESS))
    assert rig.link.commands() == [], "the panel thread sent directly"
    assert len(rig.drain_pending()) == 1


def test_queued_commands_drain_exactly_once(rig):
    rig._on_button(ev(Button.ABORT, EventKind.PRESS))
    assert len(rig.drain_pending()) == 1
    assert rig.drain_pending() == []


# --------------------------------------------------------------------------- #
# Block conditions
# --------------------------------------------------------------------------- #


def arm_refusal(sup):
    """Try to start the gesture and return why it was refused.

    Asserting on ``can_start()`` alone would be a vacuous test: it is False
    whenever nothing has been pressed yet, so it would pass with an empty
    block list. The observable that actually distinguishes "blocked" from
    "not asked yet" is a refused press.
    """
    sup.arm.press()
    st = sup.arm_status
    assert st.phase.value == "BLOCKED", f"expected a refusal, got {st.phase.value}"
    return (st.block + " " + st.block_advice).lower()


def test_no_link_blocks_arming(rig):
    make_ready(rig)
    rig.link.drop()
    rig._publish_blocks()
    assert "link" in arm_refusal(rig)


def test_a_degraded_link_blocks_arming(rig):
    make_ready(rig)
    rig.link.degrade()
    rig._publish_blocks()
    assert arm_refusal(rig)


def test_no_loaded_mission_blocks_arming(rig):
    make_ready(rig, mission_id="-")
    rig._publish_blocks()
    assert "mission" in arm_refusal(rig)


def test_the_dash_mission_id_is_not_a_loaded_mission(rig):
    """``"-"`` is the console's placeholder for none. Treating it as a real
    mission would arm the boat with nothing to run."""
    make_ready(rig, mission_id="-")
    assert rig._has_loaded_mission() is False


def test_stale_telemetry_blocks_arming(rig):
    make_ready(rig, age=999.0)
    rig._publish_blocks()
    assert arm_refusal(rig)


def test_a_healthy_boat_with_a_mission_arms(rig):
    """The other direction, and the one that gets forgotten: every condition
    above exists to protect the arm, and if any of them can fire on a clean
    boat the interlock is noise and will be switched off."""
    make_ready(rig, age=0.01)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.can_start(), rig.arm_status.block_advice


def hold_to_ready(sup, screen_config, step_s=0.05):
    """Press and tick until the hold completes, stopping at the READY window."""
    sup.arm.press()
    limit = int((screen_config.arm_hold_ms / 1000.0) / step_s) + 10
    for _ in range(limit):
        sup.vclock.advance(step_s)
        sup.arm.tick()
        if sup.arm.fire_count:
            # Fired and already disarmed by the supervisor's callback, so the
            # phase has gone straight past ARMED.
            return sup.arm_status
        if sup.arm_status.phase.value in ("READY", "BLOCKED"):
            return sup.arm_status
    raise AssertionError(
        f"the hold never completed; phase={sup.arm_status.phase.value}"
    )


def complete_gesture(sup, screen_config, step_s=0.05):
    """Hold to READY, then let the countdown run out so the arm fires."""
    hold_to_ready(sup, screen_config, step_s)
    if sup.arm_status.phase.value != "READY":
        return sup.arm_status
    limit = int(screen_config.arm_countdown_s / step_s) + 10
    for _ in range(limit):
        sup.vclock.advance(step_s)
        sup.arm.tick()
        if sup.arm.fire_count:
            break
    return sup.arm_status


# --------------------------------------------------------------------------- #
# The alarm window
# --------------------------------------------------------------------------- #


def test_a_current_failure_blocks_arming(rig):
    make_ready(rig)
    rig.events.fail("test", "something is wrong right now")
    rig._publish_blocks()
    arm_refusal(rig)


def test_an_old_failure_stops_blocking(rig):
    """A failure the operator has already seen and dealt with must not keep
    the boat disarmed for the rest of the survey. If it did, the only fixes
    would be to clear the event log or restart the kiosk — and an interlock
    with no in-the-moment way out is an interlock that gets removed."""
    make_ready(rig)
    rig.events.fail("test", "an old failure")
    age_the_log(rig, ALARM_WINDOW_S + 1)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.phase.value == "READY", rig.arm_status.block_advice


def age_the_log(sup, seconds):
    """Backdate every event in the log by ``seconds``.

    ``EventLog`` stamps entries with the real ``time.monotonic``, so the
    supervisor's injectable clock cannot move them. Backdating the stored
    timestamps states the intent directly — "this failure happened a while
    ago" — instead of sleeping, which would make the suite slow and flaky.
    """
    from collections import deque
    from dataclasses import replace

    log = sup.events
    aged = deque(
        (replace(e, mono_time=e.mono_time - seconds) for e in log.recent(10_000)),
        maxlen=log._events.maxlen,
    )
    log._events.clear()
    log._events.extend(aged)


def test_clearing_the_log_clears_the_block_immediately(rig):
    make_ready(rig)
    rig.events.fail("test", "boom")
    rig._publish_blocks()
    arm_refusal(rig)
    rig.events.clear()
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.phase.value == "READY", rig.arm_status.block_advice


def test_a_warning_does_not_block_arming(rig):
    """Only failures block. A warning is information."""
    make_ready(rig)
    rig.events.warn("test", "a warning, not a failure")
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.phase.value == "READY", rig.arm_status.block_advice


def test_a_budget_overrun_does_not_permanently_disarm_the_boat(rig):
    """A video stream the operator has already turned down must not keep the
    boat disarmed, just because the overrun is still in the event log."""
    make_ready(rig)
    rig.events.fail("budget", "the link is carrying 3000 kbps")
    age_the_log(rig, ALARM_WINDOW_S + 1)
    rig._publish_blocks()
    hold_to_ready(rig, rig.screen)
    assert rig.arm_status.phase.value == "READY", rig.arm_status.block_advice


# --------------------------------------------------------------------------- #
# The tick
# --------------------------------------------------------------------------- #


def test_a_tick_beats_the_heartbeat(rig):
    """The watchdog can only tell a frozen UI from a running one if the UI
    says hello. Forgetting this makes the watchdog fire on a perfectly healthy
    kiosk."""
    before = rig.heartbeat.beats
    rig.tick()
    assert rig.heartbeat.beats == before + 1


def test_a_tick_keeps_the_budget_current(rig):
    rig.tick()
    rig.link.telemetry_rx += 10
    rig.tick()
    assert rig.budget_report is not None


def test_a_down_link_resets_the_margin_instead_of_measuring_nonsense(rig):
    make_ready(rig)
    for _ in range(5):
        rig.link.telemetry_rx += 10
        rig.vclock.advance(0.2)
        rig.tick()
    assert rig.link_margin.quality.value != "UNKNOWN"
    rig.link.drop()
    rig.vclock.advance(0.2)
    rig.tick()
    assert rig.link_margin.quality.value == "UNKNOWN"


def test_packet_loss_shows_up_as_a_link_problem(rig):
    """A link that is up but dropping a quarter of its telemetry is not a
    healthy link, and must not read as one.

    Packets arrive at a quarter of the rate the boat is configured to send, so
    the loss is measured against what *should* have arrived rather than
    against what did.
    """
    make_ready(rig)
    for i in range(40):
        rig.vclock.advance(0.2)
        if i % 4 == 0:
            rig.link.telemetry_rx += 1
        rig.tick()
    margin = rig.link_margin
    assert margin.loss_pct > 15.0, f"loss {margin.loss_pct:.1f} % was not measured"
    assert margin.quality.value in ("FAIR", "POOR", "CRITICAL")


# --------------------------------------------------------------------------- #
# Views and stats
# --------------------------------------------------------------------------- #


def test_stats_count_sent_refused_and_safety_separately(rig):
    make_ready(rig)
    rig._publish_blocks()
    rig.dispatch("START_MISSION")  # refused
    rig.send_safety("ABORT")  # sent, safety
    rig.dispatch("ABORT")  # sent, safety
    stats = rig.stats()
    assert stats.commands_refused == 1
    assert stats.commands_sent == 2
    assert stats.safety_commands == 2


def test_request_status_is_not_counted_as_a_safety_command(rig):
    """It is ungated, so it is safe to send, but it is not the operator
    stopping the boat and must not inflate the safety count that the panel
    shows as reassurance."""
    make_ready(rig)
    rig.send_safety("REQUEST_STATUS")
    assert rig.stats().safety_commands == 0


def test_the_views_are_snapshots_not_live_objects(rig):
    make_ready(rig)
    rig.tick()
    assert rig.link_margin is not None
    assert rig.budget_report is not None
    assert rig.liveness is not None
    assert rig.arm_status is not None


def test_a_dispatch_result_summarises_both_ways(rig):
    make_ready(rig)
    rig._publish_blocks()
    refused = rig.dispatch("START_MISSION")
    assert "refused" in refused.summary()
    sent = rig.send_safety("ABORT")
    assert "sent" in sent.summary()


def test_no_panel_is_a_legitimate_configuration(rig):
    """A tablet in a housing with no switch panel. Not an error."""
    assert rig.panel is None
    rig.start()
    assert rig.running
    rig.stop()
    assert not rig.running


def test_start_and_stop_are_idempotent(rig):
    rig.start()
    rig.start()
    rig.stop()
    rig.stop()
    assert not rig.running


# --------------------------------------------------------------------------- #
# Attended manual control
# --------------------------------------------------------------------------- #


def test_take_manual_is_dispatched_like_any_other_command(rig):
    rig.request_command("MANUAL")
    results = rig.drain_pending()
    assert [r.command for r in results] == ["MANUAL"]
    assert results[0].ok
    assert rig.link.commands() == ["MANUAL"]
    assert rig.link.sent[0][1] == {"confirm": True}


def test_release_manual_is_dispatched(rig):
    rig.request_command("AUTO")
    results = rig.drain_pending()
    assert [r.command for r in results] == ["AUTO"]
    assert rig.link.commands() == ["AUTO"]


def test_only_the_newest_manual_setpoint_is_sent(rig):
    """A queue would drain slower than a 10 Hz UI fills it, and the boat would
    drive on a throttle the operator released seconds ago."""
    rig.request_manual_setpoint(10.0, 5.0)
    rig.request_manual_setpoint(25.0, -5.0)
    rig.request_manual_setpoint(30.0, -10.0)

    rig.drain_pending()

    assert rig.link.commands() == ["MANUAL_CONTROL"]
    assert rig.link.sent[0][1] == {"throttle_pct": 30.0, "steering_pct": -10.0}


def test_manual_setpoint_is_never_retransmitted(rig):
    """The boat stops if fresh setpoints stop arriving. Replaying an old
    throttle because its ACK was lost is exactly how that fails."""
    rig.request_manual_setpoint(20.0, 0.0)
    rig.drain_pending()

    assert rig.link.commands() == ["MANUAL_CONTROL"]
    assert rig.link.retransmit_flags == [False]


def test_manual_setpoint_is_clamped_by_the_console(rig):
    rig.request_manual_setpoint(1_000.0, -1_000.0)
    rig.drain_pending()

    args = rig.link.sent[0][1]
    assert args["throttle_pct"] == rig.app.cfg.manual_max_throttle_pct
    assert args["steering_pct"] == -rig.app.cfg.manual_max_steering_pct


def test_manual_setpoints_do_not_inflate_the_command_counters(rig):
    """They are a heartbeat, not a mission command; the panel's command count
    must not tick ten times a second."""
    before = rig.stats().commands_sent
    rig.request_manual_setpoint(10.0, 0.0)
    rig.drain_pending()
    assert rig.stats().commands_sent == before


def test_a_manual_setpoint_and_a_queued_command_both_drain(rig):
    """One UI tick may carry a mode switch and a stick position; neither may
    swallow the other."""
    rig.request_command("MANUAL")
    rig.request_manual_setpoint(15.0, 2.0)
    results = rig.drain_pending()

    assert [r.command for r in results] == ["MANUAL"]
    assert rig.link.commands() == ["MANUAL", "MANUAL_CONTROL"]


def test_draining_clears_the_pending_setpoint(rig):
    rig.request_manual_setpoint(15.0, 2.0)
    rig.drain_pending()
    rig.drain_pending()
    assert rig.link.commands() == ["MANUAL_CONTROL"]
