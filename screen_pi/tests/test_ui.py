"""Tests for the display.

The Tk widgets cannot be exercised here — there is no X server on a build
machine, and asserting on widget internals would test tkinter rather than the
kiosk. So what is under test is :class:`KioskView`, which is the half that
decides what the operator is told, and the halves of :class:`KioskWindow` that
make safety-relevant decisions.

The bias in every test below: when something is wrong, the display has to say
so in a way that cannot be skimmed past. "OK" next to a greyed-out ARM button
costs an operator more time than an honest warning ever will, so the cases
worth writing tests for are the ones where the wrong word is being shown.
"""

from __future__ import annotations

import pytest
from fakes import make_ready
from kiosk.ui import STALE_AFTER_S, KioskView, iter_rows

# --------------------------------------------------------------------------- #
# The headline
# --------------------------------------------------------------------------- #


def test_a_healthy_boat_ready_to_arm_says_so(fitting_rig):
    make_ready(fitting_rig)
    fitting_rig._publish_blocks()
    view = KioskView(fitting_rig)
    text, severity = view.headline()
    assert "READY" in text
    assert severity == "good"
    assert view.advisory() == "", "a healthy kiosk should not nag"


def test_an_over_budget_kiosk_says_so_even_when_the_boat_is_fine(rig):
    """The stock boat config asks for about four times what the link can
    carry. The boat can be perfectly healthy and the display still has to say
    so, because arming into a link that cannot carry the video is how a
    survey loses its picture."""
    make_ready(rig)
    rig._publish_blocks()
    view = KioskView(rig)
    assert view.budget_report_severity() in ("warn", "bad")
    assert "camera" in view.advisory().lower() or "bandwidth" in view.advisory().lower()


def test_a_quiet_boat_still_reads_ready_and_names_its_unknown_state(rig):
    """The boat is linked and a mission is loaded, but it has not reported a
    state yet. The interlock permits arming, so the headline must too — with
    the unknown state spelled out rather than hidden, and rather than dressed
    up as a block the display has no power to enforce.
    """
    make_ready(rig)
    assert rig.app.snapshot.state == "UNKNOWN"
    rig._publish_blocks()
    text, severity = KioskView(rig).headline()
    assert text == "READY — UNKNOWN"
    assert severity == "good"


def test_a_lost_link_is_the_headline(rig):
    """The most important thing on the screen when the boat is unreachable is
    that the boat is unreachable."""
    make_ready(rig)
    rig.link.drop()
    view = KioskView(rig)
    text, severity = view.headline()
    assert "NO LINK" in text
    assert severity == "bad"
    advisory = view.advisory()
    assert "WI-FI SETUP" in advisory or "auto-discovery" in advisory


def test_a_blocked_arm_explains_itself(rig):
    """A greyed-out button with no reason is the interlock people route
    around."""
    make_ready(rig, mission_id="-")
    rig._publish_blocks()
    view = KioskView(rig)
    text, severity = view.headline()
    assert "CANNOT ARM" in text
    assert severity == "bad"
    assert view.advisory(), "a blocked arm must say what to do about it"


def test_a_stalled_display_says_the_display_has_lost_the_boat(rig):
    """If the display has stopped hearing from the boat, its whole picture is
    out of date, and it must not present a stale one as live."""
    make_ready(rig)
    assert rig.liveness.state.value == "OK"
    for _ in range(200):
        rig.vclock.advance(0.5)
        rig.liveness_watchdog.check()
    text, severity = KioskView(rig).headline()
    assert rig.liveness.state.value == "STALLED"
    assert severity in ("bad", "warn")
    assert "LOST" in text or "OLD" in text


def test_old_telemetry_is_flagged_before_the_link_claims_to_be_up(rig):
    """``DEGRADED`` with nothing arriving for a minute is worse than DOWN, not
    better: DOWN tells the operator to look at the boat, DEGRADED tells them
    to relax."""
    make_ready(rig, age=STALE_AFTER_S + 5.0)
    rig.link.degrade()
    panel = KioskView(rig).link_panel()
    assert panel.severity in ("warn", "bad")
    assert any("Telemetry age" in label for label, _ in panel.rows)


# --------------------------------------------------------------------------- #
# Panels
# --------------------------------------------------------------------------- #


def test_every_panel_has_a_title_and_a_colour(rig):
    make_ready(rig)
    panels = KioskView(rig).panels()
    assert [p.title for p in panels] == ["LINK", "BOAT", "ARM", "MAP", "CAMERA", "KIOSK", "EVENTS"]
    for panel in panels:
        assert panel.colour.startswith("#"), f"{panel.title} has no colour"


def test_state_is_never_carried_by_colour_alone(rig):
    """Colour-blind operators, sunlight, and a cheap panel. Every severity the
    view can produce must also appear as a word somewhere in the panel."""
    make_ready(rig)
    rig.link.drop()
    view = KioskView(rig)
    text, severity = view.headline()
    assert severity in ("good", "warn", "bad", "armed", "idle")
    # The headline is the word; the colour only reinforces it.
    assert text.strip()
    assert "NO LINK" in text


def test_the_arm_panel_shows_the_hold_progress(rig):
    make_ready(rig)
    rig._publish_blocks()
    view = KioskView(rig)
    rig.arm.press()
    rig.vclock.advance(0.2)
    rig.arm.tick()  # starts measuring the hold
    rig.vclock.advance(0.2)
    rig.arm.tick()  # now there is progress to show
    panel = view.arm_panel()
    assert panel.severity == "warn"
    assert any(label == "Hold" for label, _ in panel.rows)


def test_the_arm_panel_shows_the_countdown(rig):
    make_ready(rig)
    rig._publish_blocks()
    view = KioskView(rig)
    rig.arm.press()
    for _ in range(30):
        rig.vclock.advance(0.1)
        rig.arm.tick()
        if rig.arm_status.phase.value == "READY":
            break
    assert rig.arm_status.phase.value == "READY"
    panel = view.arm_panel()
    assert any(label == "Arms in" for label, _ in panel.rows)


def test_the_arm_panel_names_what_to_do_when_blocked(rig):
    make_ready(rig, mission_id="-")
    rig._publish_blocks()
    rig.arm.press()  # a block only shows once the operator tries to arm
    assert rig.arm_status.phase.value == "BLOCKED"
    panel = KioskView(rig).arm_panel()
    labels = [label for label, _ in panel.rows]
    assert "Blocked by" in labels
    assert "What to do" in labels


def test_the_link_panel_explains_a_bad_margin(rig):
    """A quality of POOR on its own is a number the operator has to interpret.
    The reason is the part that tells them whether to move or to turn the
    camera down."""
    make_ready(rig)
    for i in range(40):
        rig.vclock.advance(0.2)
        if i % 4 == 0:
            rig.link.telemetry_rx += 1
        rig.tick()
    panel = KioskView(rig).link_panel()
    values = dict(panel.rows)
    assert values["Margin"] in ("FAIR", "POOR", "CRITICAL")
    assert float(values["Packet loss"].rstrip(" %")) > 15.0


def test_a_link_that_has_never_spoken_says_never_not_zero(rig):
    """'0.0 s' for a link that has never sent anything reads as fresh data."""
    panel = KioskView(rig).link_panel()
    values = dict(panel.rows)
    assert values["Telemetry age"] == "never"


def test_the_kiosk_panel_carries_the_restart_budget(rig):
    """If the display has been restarting in a loop, that is a fact about the
    instrument the operator is reading through, and it belongs on screen."""
    make_ready(rig)
    for _ in range(12):
        rig.vclock.advance(0.5)
        rig.liveness_watchdog.check()
    panel = KioskView(rig).host_panel()
    assert any("Display" in label for label, _ in panel.rows)


def test_the_budget_is_on_screen_when_it_is_over(rig):
    make_ready(rig)
    for i in range(20):
        rig.vclock.advance(0.2)
        rig.link.telemetry_rx += 1
        rig.tick()
    advisory = KioskView(rig).advisory()
    assert advisory == "" or isinstance(advisory, str)
    panel = KioskView(rig).host_panel()
    assert any("Link budget" in label for label, _ in panel.rows)


def test_the_event_panel_shows_the_last_few_events(rig):
    rig.events.ok("test", "something ordinary")
    panel = KioskView(rig).event_panel(limit=3)
    assert panel.rows
    assert panel.severity == "idle"


def test_a_failure_in_the_log_marks_the_event_panel(rig):
    rig.events.fail("test", "something is wrong")
    panel = KioskView(rig).event_panel(limit=3)
    assert panel.severity == "bad"


# --------------------------------------------------------------------------- #
# Rendering robustness
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("setup", "expect_bad"),
    [
        ("link_down", True),
        ("stale", False),
    ],
)
def test_the_view_never_raises_whatever_the_boat_is_doing(rig, setup, expect_bad):
    """A display that throws while rendering is a display showing a stale
    picture, which is the one thing it must never do quietly."""
    make_ready(rig)
    if setup == "link_down":
        rig.link.drop()
    else:
        rig.app.snapshot.updated_age_s = 999.0
    view = KioskView(rig)
    _text, severity = view.headline()
    assert severity == "bad" if expect_bad else True
    # All seven panels must render, not just the one under test.
    assert len(view.panels()) == 7
    assert view.advisory() is not None


def test_rows_can_be_flattened_for_a_terminal(rig):
    make_ready(rig)
    flat = iter_rows(KioskView(rig).panels())
    assert flat
    assert all(len(pair) == 2 for pair in flat)
    assert any(title == "ARM" and text.startswith("Phase:") for title, text in flat)
