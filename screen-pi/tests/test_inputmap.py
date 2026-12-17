"""Tests for the physical button layer.

The panel is the one part of the kiosk that works when the screen does not, so
the tests are weighted towards the failure modes a GPIO on a boat actually
produces: contact bounce, ESC noise, a long hold, and a button that is only
ever half-pressed.

All of it runs on :class:`kiosk.inputmap.Clock`, so a test that verifies a
1.2 s hold takes no wall-clock time at all.
"""

from __future__ import annotations

import pytest
from kiosk.inputmap import (
    DEFAULT_LABELS,
    Button,
    ButtonEvent,
    ButtonSpec,
    EventKind,
    FakeButtonPanel,
    specs_from_config,
)


@pytest.fixture
def clock():
    from kiosk.inputmap import Clock

    return Clock()


def spec(button=Button.HOLD, gpio=17, hold_ms=1200):
    return ButtonSpec(button=button, gpio=gpio, hold_ms=hold_ms, label=button.value)


def kinds(events):
    return [e.kind for e in events]


def of(events, kind):
    return [e for e in events if e.kind is kind]


# --------------------------------------------------------------------------- #
# Debounce
# --------------------------------------------------------------------------- #


def test_a_press_is_not_reported_until_the_debounce_window_passes(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    panel.press(Button.HOLD)
    assert panel.advance(0.005) == [], "reported a press 5 ms in"
    assert panel.advance(0.030) == [], "reported a press 35 ms in, debounce is 40 ms"
    events = panel.advance(0.010)  # 45 ms total
    assert kinds(events) == [EventKind.PRESS]


def test_contact_bounce_produces_exactly_one_press(clock):
    """Switch chatter is 1-20 ms. A 40 ms debounce exists precisely to
    swallow it, and this is the test that says so."""
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    panel.bounce(Button.HOLD, pulses=6, width_s=0.006)
    events = panel.advance(0.1)
    assert kinds(events) == []
    # And a real press afterwards still works: bounce must not wedge the pin.
    panel.press(Button.HOLD)
    events = panel.advance(0.05)
    assert kinds(events) == [EventKind.PRESS]


def test_a_release_is_also_debounced(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    panel.press(Button.HOLD)
    panel.advance(0.05)
    panel.release(Button.HOLD)
    assert panel.advance(0.01) == []
    events = panel.advance(0.05)
    assert kinds(events) == [EventKind.RELEASE]


def test_a_quick_tap_produces_press_and_release_but_no_hold(clock):
    panel = FakeButtonPanel([spec(hold_ms=1200)], debounce_ms=40, clock=clock)
    events = panel.hold(Button.HOLD, seconds=0.2)
    assert kinds(events) == [EventKind.PRESS, EventKind.RELEASE]
    assert of(events, EventKind.HOLD_COMPLETE) == []


# --------------------------------------------------------------------------- #
# Hold gestures
# --------------------------------------------------------------------------- #


def test_a_hold_button_fires_only_after_the_full_duration(clock):
    panel = FakeButtonPanel([spec(hold_ms=1200)], debounce_ms=40, clock=clock)
    panel.press(Button.HOLD)
    events = panel.advance(1.10)
    assert of(events, EventKind.HOLD_COMPLETE) == [], "fired 100 ms early"
    events = panel.advance(0.20)
    assert len(of(events, EventKind.HOLD_COMPLETE)) == 1


def test_hold_complete_reports_how_long_it_was_held(clock):
    """The event log shows the operator what actually happened. If a switch is
    marginal and fires at 1.21 s instead of 1.20 s, that is in the record."""
    panel = FakeButtonPanel([spec(hold_ms=1200)], debounce_ms=40, clock=clock)
    events = panel.hold(Button.HOLD, seconds=2.0)
    done = of(events, EventKind.HOLD_COMPLETE)[0]
    # Fires at hold_ms plus HOLD_MARGIN_MS, quantised to the 4 ms poll.
    assert done.held_ms == pytest.approx(1210, abs=8)
    assert done.summary().startswith("HOLD held 12")
    assert done.summary().endswith("ms")


def test_a_long_hold_fires_exactly_once(clock):
    """Ten seconds of holding the emergency-stop button must produce one
    command, not fifty."""
    panel = FakeButtonPanel([spec(hold_ms=1200)], debounce_ms=40, clock=clock)
    panel.press(Button.HOLD)
    events: list[ButtonEvent] = []
    for _ in range(100):
        events.extend(panel.advance(0.1))
    assert len(of(events, EventKind.HOLD_COMPLETE)) == 1


def test_releasing_and_pressing_again_is_a_second_gesture(clock):
    """Not a stuck contact: two deliberate presses are two gestures."""
    panel = FakeButtonPanel([spec(hold_ms=1200)], debounce_ms=40, clock=clock)
    first = panel.hold(Button.HOLD, seconds=2.0)
    second = panel.hold(Button.HOLD, seconds=2.0)
    assert len(of(first, EventKind.HOLD_COMPLETE)) == 1
    assert len(of(second, EventKind.HOLD_COMPLETE)) == 1


def test_abort_fires_on_press_with_no_hold(clock):
    """The one control where every millisecond of gate is a millisecond the
    boat keeps thrusting."""
    panel = FakeButtonPanel(
        [ButtonSpec(button=Button.ABORT, gpio=17, hold_ms=0)],
        debounce_ms=40,
        clock=clock,
    )
    panel.press(Button.ABORT)
    events = panel.advance(0.05)
    assert kinds(events) == [EventKind.PRESS]
    assert events[0].button is Button.ABORT


# --------------------------------------------------------------------------- #
# The hold margin
# --------------------------------------------------------------------------- #


def test_a_press_exactly_at_the_threshold_does_not_fire(clock):
    """HOLD_MARGIN_MS exists so a bounce that straddles the debounce window
    cannot be mistaken for a completed hold."""
    panel = FakeButtonPanel([spec(hold_ms=1000)], debounce_ms=40, clock=clock)
    panel.press(Button.HOLD)
    events = panel.advance(1.02)  # past the hold, inside the margin
    assert of(events, EventKind.HOLD_COMPLETE) == []


# --------------------------------------------------------------------------- #
# Construction
# --------------------------------------------------------------------------- #


def test_a_panel_with_no_buttons_is_refused():
    with pytest.raises(ValueError, match="no buttons"):
        FakeButtonPanel([])


def test_duplicate_buttons_are_refused():
    with pytest.raises(ValueError, match="duplicate button"):
        FakeButtonPanel([spec(Button.HOLD, 17), spec(Button.HOLD, 27)])


def test_two_buttons_on_one_pin_are_refused():
    with pytest.raises(ValueError, match="share a GPIO pin"):
        FakeButtonPanel([spec(Button.HOLD, 17), spec(Button.ABORT, 17)])


def test_pullup_is_mandatory():
    """A momentary button to GND is active-low. Without the pull-up a broken
    wire floats and the panel can invent presses it never saw."""
    with pytest.raises(ValueError, match="invent presses"):
        FakeButtonPanel([spec()], pullup=False)


def test_negative_debounce_is_refused():
    with pytest.raises(ValueError, match="debounce_ms"):
        FakeButtonPanel([spec()], debounce_ms=-1)


# --------------------------------------------------------------------------- #
# Config wiring
# --------------------------------------------------------------------------- #


def test_hold_policy_comes_from_the_config_module():
    """ABORT is the only bindable button that does not need a hold. That
    asymmetry lives in kiosk.config so it can be reviewed, not scattered
    through a hardware driver."""
    specs = {
        s.button: s
        for s in specs_from_config(
            {"ABORT": 17, "HOLD": 27, "RETURN_HOME": 22, "START": 23}, hold_ms=1200
        )
    }
    assert specs[Button.ABORT].hold_ms == 0
    assert specs[Button.HOLD].hold_ms == 1200
    assert specs[Button.RETURN_HOME].hold_ms == 1200
    assert specs[Button.START].hold_ms == 1200


def test_specs_from_config_keeps_the_pin_and_label():
    specs = specs_from_config({"ABORT": 17}, hold_ms=1200, labels=DEFAULT_LABELS)
    assert specs[0].gpio == 17
    assert specs[0].label == "ABORT (instant)"


def test_every_button_has_a_label_that_says_whether_it_needs_a_hold():
    """The panel legend and the touchscreen must never disagree about what a
    button does."""
    for name, label in DEFAULT_LABELS.items():
        if name == "ABORT":
            assert "instant" in label
        else:
            assert "hold" in label.lower()


# --------------------------------------------------------------------------- #
# Injection and introspection
# --------------------------------------------------------------------------- #


def test_a_button_that_is_never_released_stays_held(clock):
    """A stuck-low line, or a switch that has mechanically welded shut. The
    panel must report it as held, not as a press-and-forget."""
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    panel.press(Button.HOLD)
    panel.advance(0.05)
    assert panel.is_held(Button.HOLD) is True
    assert panel.advance(60.0) == [], "a permanently held button kept emitting"
    assert panel.is_held(Button.HOLD) is True


def test_is_held_reflects_the_debounced_state(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    assert panel.is_held(Button.HOLD) is False
    panel.press(Button.HOLD)
    panel.advance(0.05)
    assert panel.is_held(Button.HOLD) is True
    panel.release(Button.HOLD)
    panel.advance(0.05)
    assert panel.is_held(Button.HOLD) is False


def test_recent_events_are_kept_for_the_log(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    panel.hold(Button.HOLD, seconds=0.1)
    assert [e.button for e in panel.recent_events] == [Button.HOLD, Button.HOLD]


def test_the_event_buffer_is_bounded(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=20, clock=clock)
    for _ in range(150):
        panel.hold(Button.HOLD, seconds=0.05)
    assert len(panel.recent_events) <= 200


def test_pressing_an_unbound_button_is_an_error(clock):
    panel = FakeButtonPanel(
        [spec(Button.ABORT, 17, hold_ms=0)], debounce_ms=40, clock=clock
    )
    with pytest.raises(ValueError, match="no GPIO bound"):
        panel.press(Button.HOLD)


def test_legend_is_label_then_action(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    assert panel.legend() == [("HOLD", "HOLD")]


# --------------------------------------------------------------------------- #
# The clock
# --------------------------------------------------------------------------- #


def test_the_test_clock_cannot_go_backwards():
    from kiosk.inputmap import Clock

    c = Clock()
    c.advance(1.0)
    with pytest.raises(ValueError, match="backwards"):
        c.advance(-1.0)


def test_start_and_stop_are_idempotent(clock):
    panel = FakeButtonPanel([spec(hold_ms=0)], debounce_ms=40, clock=clock)
    panel.start()
    panel.start()
    panel.stop()
    panel.stop()
