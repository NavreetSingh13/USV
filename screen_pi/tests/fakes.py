"""Test doubles shared across the kiosk's integration-style tests.

These live in their own module because two test files need them — the
supervisor's policy tests and the display's tests — and a test module importing
another test module is a sign the doubles were in the wrong place all along.

The rule these doubles follow: stand-ins return the *real* types.
:class:`FakeLink` hands back a genuine ``LinkState`` and a genuine
``CommandTicket``, and the app is a real ``GroundStationApp`` with only its
link and video swapped. A duck-typed stub that merely looks equal does not
work here: the console compares link state with ``not in`` against the enum, so
a lookalike is "not UP", every start is refused, and the tests pass while
testing nothing.
"""

from __future__ import annotations

from gs.app import GroundStationApp
from gs.link import CommandTicket, LinkState
from kiosk.config import ScreenConfig
from kiosk.inputmap import Button, ButtonEvent, ButtonSpec, FakeButtonPanel
from kiosk.supervisor import Supervisor

__all__ = [
    "FakeLink",
    "FakeVideo",
    "arm_through",
    "build_rig",
    "ev",
    "make_app",
    "make_ready",
    "panel_for",
    "screen_cfg_like",
]


class FakeLink:
    """A link whose state, counters and round trip are written by the test."""

    def __init__(self):
        self._state = LinkState.DOWN
        self.telemetry_rx = 0
        self.rtt_ms = -1.0
        self.sent: list[tuple[str, dict]] = []
        #: The ``retransmit`` flag of every send, in the same order as
        #: ``sent``. Manual setpoints must never appear here as ``True``.
        self.retransmit_flags: list[bool] = []
        self._seq = 0

    # -- the surface Supervisor and the console use ----------------------- #
    @property
    def state(self):
        return self._state

    def stats(self):
        return {"telemetry_rx": self.telemetry_rx, "rtt_ms": self.rtt_ms}

    def send_command(self, command, args=None, *, retransmit=True):
        self.sent.append((str(getattr(command, "value", command)), dict(args or {})))
        self.retransmit_flags.append(retransmit)
        self._seq += 1
        # Pending, not acknowledged: the kiosk's job is to send, and the boat
        # is a separate box that has not replied yet.
        return CommandTicket(command=command, args=dict(args or {}), seq=self._seq, sent_at=0.0)

    def start(self):
        pass

    def stop(self):
        pass

    # -- test controls --------------------------------------------------- #
    def bring_up(self, rx=0, rtt_ms=20.0):
        self._state = LinkState.UP
        self.telemetry_rx = rx
        self.rtt_ms = rtt_ms

    def degrade(self):
        self._state = LinkState.DEGRADED

    def drop(self):
        self._state = LinkState.DOWN

    def commands(self):
        return [name for name, _ in self.sent]


class FakeVideo:
    def __init__(self):
        self._state = "WAITING"

    @property
    def state(self):
        return self._state

    def stats(self):
        return {"bytes_rx": 0, "frames_ok": 0, "fps": 0.0}

    def start(self):
        pass

    def stop(self):
        pass

    def set_state(self, state: str):
        self._state = state


def make_app(gs_cfg, events, clock, link=None, video=None):
    """A real GroundStationApp whose link and video are replaced."""
    app = GroundStationApp(gs_cfg, events, now_fn=clock.now)
    app.link = link or FakeLink()
    app.video = video or FakeVideo()
    return app


def panel_for(screen_cfg, clock):
    specs = [
        ButtonSpec(button=Button.START, gpio=4, hold_ms=0, label="START"),
        ButtonSpec(button=Button.ABORT, gpio=5, hold_ms=0, label="ABORT"),
        ButtonSpec(button=Button.HOLD, gpio=6, hold_ms=0, label="HOLD"),
        ButtonSpec(button=Button.RETURN_HOME, gpio=7, hold_ms=0, label="HOME"),
    ]
    return FakeButtonPanel(specs, debounce_ms=40, clock=clock)


def build_rig(gs_config, screen_config, events, clock):
    link = FakeLink()
    app = make_app(gs_config, events, clock, link=link)
    sup = Supervisor(
        gs_config,
        screen_config,
        app=app,
        events=events,
        clock=clock.now,
        now_fn=clock.now,
    )
    sup.link = link
    sup.vclock = clock
    return sup


def screen_cfg_like(base, **over):
    return ScreenConfig(
        video_dir=base.video_dir,
        event_log_dir=base.event_log_dir,
        **over,
    )


def ev(button, kind, held_ms=0, at=0.0):
    return ButtonEvent(button=button, kind=kind, held_ms=held_ms, at=at)


def make_ready(sup, mission_id="survey-a", age=0.0):
    """Put the boat in the state the supervisor needs before it will arm.

    Link up, mission loaded, telemetry fresh, nothing alarming. Anything left
    out of this helper is a precondition the test did not mean to exercise.

    Both ``updated_mono`` and ``updated_age_s`` are set: ``refresh()``
    recomputes the age from the former, but a test that has not called
    ``refresh()`` yet still reads the latter, and it starts at infinity —
    which would make every test look like it had stale telemetry.
    """
    sup.link.bring_up(rx=100, rtt_ms=20.0)
    snap = sup.app.snapshot
    snap.mission_id = mission_id
    snap.updated_mono = sup._clock() - age
    snap.updated_age_s = age
    return snap


def arm_through(sup, events_):
    """Drive the full arm gesture and return the results."""
    out = []
    for event in events_:
        sup._on_button(event)
        out.extend(sup.drain_pending())
    # The gate completes on the UI tick, which is what the UI thread calls.
    sup._publish_blocks()
    sup.arm.press()
    sup.arm.tick()
    return out
