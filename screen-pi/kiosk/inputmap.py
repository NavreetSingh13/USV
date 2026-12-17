"""Physical button input: debounce, hold gestures, and a simulator.

The buttons on this box are not a nicety. They exist because the moments that
matter — the boat is 1 km away, the camera shows spray, the operator needs to
look at the water rather than at a screen — are exactly the moments when
touching a screen is worst. So ABORT, HOLD and RETURN_HOME are on the panel,
reachable by feel, and this module is what turns their GPIO lines into
deliberate gestures.

The hard part is not reading a pin. It is that a GPIO on a boat is a noisy
place. Thruster ESCs produce PWM on adjacent pins, the HaLow radio is 30 cm
away, a latching breaker can bounce, and a 20 A contactor snapping in will
put a spike on the 3V3 rail. So:

* Debounce is **edge-based and time-quantised**: a level change must persist
  for ``debounce_ms`` before it is believed. Polling at 10 ms makes a 5 ms
  bounce impossible to see twice, which is the actual mechanism that stops
  double-fires.
* Every button is **active-low with a pull-up**, because that is how a
  momentary button to GND is actually wired and it is the only topology that
  fails safe: a broken wire or a pulled-up line reads as "not pressed", so a
  severed button can never fabricate an abort.
* HOLD-class buttons need a **sustained press** before they act, and ABORT
  does not, because the value of an emergency control is in it being
  immediate.

Testability
-----------
:class:`FakeButtonPanel` implements the same interface as the real panel and
runs on a virtual clock, so the whole gesture layer — debounce, hold
completion, double-fire rejection, the safety ordering — is testable on a
laptop with no GPIO and no hardware. The real panel wraps ``RPi.GPIO`` and is
imported lazily so nothing here needs a Pi to import.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum

#: GPIO edges are worth sampling faster than the debounce window, otherwise a
#: bounce that straddles a sample point is invisible and a real press can be
#: missed entirely. 4 ms against a 40 ms window is a comfortable margin.
POLL_INTERVAL_S = 0.004

#: A press must exceed the debounce window by this much to count as held
#: rather than as contact noise. Without it, a 41 ms bounce on a 40 ms
#: debounce would be accepted as a press.
HOLD_MARGIN_MS = 10.0

#: Tolerance on the time comparisons, in seconds. Subtracting two wall-clock
#: values that are each around 1e3 does not give back exactly the difference
#: you asked for, so a 40 ms window tested at precisely 40 ms can come out as
#: 39.999999 ms and fail. One microsecond is six orders of magnitude below the
#: 15 ms debounce floor and well above the float noise, so this only ever
#: makes a window inclusive, never meaningfully early.
_EPS_S = 1e-6


class Button(str, Enum):
    """Physical panel buttons, named for what they do, not where they are."""

    ABORT = "ABORT"
    HOLD = "HOLD"
    RETURN_HOME = "RETURN_HOME"
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    START = "START"


class EventKind(str, Enum):
    PRESS = "PRESS"
    RELEASE = "RELEASE"
    HOLD_COMPLETE = "HOLD_COMPLETE"


@dataclass(frozen=True)
class ButtonEvent:
    """One thing the operator did to a physical button."""

    button: Button
    kind: EventKind
    at: float
    held_ms: float = 0.0
    """How long the button had been down when this event fired. For
    ``HOLD_COMPLETE`` this is the whole point: the value proves the gesture
    was held, so the event log can show it."""

    def summary(self) -> str:
        if self.kind is EventKind.HOLD_COMPLETE:
            return f"{self.button.value} held {self.held_ms:.0f} ms"
        return f"{self.button.value} {self.kind.value.lower()}"


@dataclass
class ButtonSpec:
    """How one button behaves."""

    button: Button
    hold_ms: int
    """Milliseconds the button must be held before it acts. 0 = fire on press."""

    gpio: int | None = None
    label: str = ""
    """What is printed on the panel. Shown in the log and the on-screen legend
    so the operator never has to remember which button is which."""

    @property
    def needs_hold(self) -> bool:
        return self.hold_ms > 0


@dataclass
class _Channel:
    """Per-button debounce state."""

    spec: ButtonSpec
    raw: bool = False
    """Current raw pin level, active-low already inverted to 'pressed'."""

    stable: bool = False
    """Level after debouncing. What the rest of the system believes."""

    candidate: bool = False
    candidate_since: float = 0.0
    pressed_at: float | None = None
    fired: bool = False
    """Whether this press has already produced its action. Reset on release.
    This is the double-fire guard: a long hold that the operator let go of and
    pushed again is two presses; a 200 ms contact bounce is one."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.spec.button.value} raw={self.raw} stable={self.stable}>"


class ButtonPanel:
    """Debounce and hold-gesture logic, independent of how the pins are read.

    Subclasses supply :meth:`_read_raw` and are responsible for their own
    hardware setup. Everything above this line is identical on a Pi and in a
    test, which is the entire reason the hardware layer is this thin.
    """

    def __init__(
        self,
        specs: Iterable[ButtonSpec],
        *,
        debounce_ms: int = 40,
        pullup: bool = True,
        hold_margin_ms: float = HOLD_MARGIN_MS,
        clock: Callable[[], float] | None = None,
        on_event: Callable[[ButtonEvent], None] | None = None,
    ):
        if debounce_ms < 0:
            raise ValueError("debounce_ms must be >= 0")
        spec_list = list(specs)
        if not spec_list:
            raise ValueError("a button panel with no buttons is a typo, not a config")
        names = [s.button for s in spec_list]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate button in panel: {names}")
        pins = [s.gpio for s in spec_list if s.gpio is not None]
        if len(set(pins)) != len(pins):
            raise ValueError(f"two buttons share a GPIO pin: {pins}")
        if not pullup:
            raise ValueError(
                "button_pullup must be true. A momentary button to GND is "
                "active-low; without the pull-up a broken wire floats and the "
                "panel can invent presses it never saw."
            )
        self._specs = {s.button: s for s in spec_list}
        self._debounce_s = debounce_ms / 1000.0
        self._hold_margin_s = hold_margin_ms / 1000.0
        self._clock = clock or time.monotonic
        self._on_event = on_event
        self._channels = {s.button: _Channel(spec=s) for s in spec_list}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._events: list[ButtonEvent] = []

    # -- hardware seam ------------------------------------------------------ #

    def _read_raw(self, pin: int) -> bool:
        """Return True if the pin is *pressed*. Must invert active-low."""
        raise NotImplementedError

    def _setup(self) -> None:
        """Configure pins. Called once before the poll thread starts."""

    def _teardown(self) -> None:
        """Release pins. Called on stop, best-effort."""

    # -- lifecycle ----------------------------------------------------------- #

    def start(self) -> None:
        if self._thread is not None:
            return
        self._setup()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="screen-buttons", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._teardown()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:  # noqa: BLE001
                # A GPIO read that raises must not kill the panel; the whole
                # point of the physical buttons is that they keep working.
                pass
            self._stop.wait(POLL_INTERVAL_S)

    # -- the logic ------------------------------------------------------------ #

    def poll(self) -> list[ButtonEvent]:
        """Sample every pin once and return any events produced.

        Public because the test panel calls it with a virtual clock, and
        because a caller that already owns a timer thread may prefer to drive
        the panel itself rather than run a second thread.
        """
        out: list[ButtonEvent] = []
        with self._lock:
            now = self._clock()
            for ch in self._channels.values():
                pin = ch.spec.gpio
                if pin is None:
                    continue
                ch.raw = bool(self._read_raw(pin))
                out.extend(self._update_locked(ch, now))
            if out:
                self._events.extend(out)
                if len(self._events) > 200:
                    del self._events[:-200]
        for event in out:
            if self._on_event is not None:
                self._on_event(event)
        return out

    def _update_locked(self, ch: _Channel, now: float) -> list[ButtonEvent]:
        out: list[ButtonEvent] = []
        spec = ch.spec

        # -- debounce ---------------------------------------------------------- #
        # Edge-based, and *not* guarded on the current stable value: a release
        # has to be detectable too, which is the transition people forget.
        if ch.raw != ch.candidate:
            # A change we have not yet believed in. Restart the timer: this is
            # what makes 6 ms of chatter look like no press at all.
            ch.candidate = ch.raw
            ch.candidate_since = now
        elif ch.raw != ch.stable:
            # Same as the candidate, and it has now persisted long enough.
            if now - ch.candidate_since < self._debounce_s - _EPS_S:
                return out  # not yet; try again on the next poll
            ch.stable = ch.raw
            if ch.stable:
                ch.pressed_at = now
                ch.fired = False
                out.append(
                    ButtonEvent(button=spec.button, kind=EventKind.PRESS, at=now)
                )
            else:
                held_ms = (
                    (now - ch.pressed_at) * 1000.0 if ch.pressed_at is not None else 0.0
                )
                ch.pressed_at = None
                out.append(
                    ButtonEvent(
                        button=spec.button,
                        kind=EventKind.RELEASE,
                        at=now,
                        held_ms=held_ms,
                    )
                )

        # -- hold completion ----------------------------------------------------- #
        # Only for hold-class buttons. A button with hold_ms == 0 has already
        # done its job on the PRESS edge above, and emitting a second event
        # here would send ABORT twice.
        if ch.stable and not ch.fired and spec.needs_hold and ch.pressed_at is not None:
            held = now - ch.pressed_at
            if held >= spec.hold_ms / 1000.0 + self._hold_margin_s - _EPS_S:
                ch.fired = True
                out.append(
                    ButtonEvent(
                        button=spec.button,
                        kind=EventKind.HOLD_COMPLETE,
                        at=now,
                        held_ms=held * 1000.0,
                    )
                )
        return out

    def legend(self) -> list[tuple[str, str]]:
        """(label, action) pairs for the on-screen button legend."""
        return [
            (s.label or s.button.value, s.button.value) for s in self._specs.values()
        ]

    def is_held(self, button: Button) -> bool:
        with self._lock:
            return self._channels[button].stable

    @property
    def recent_events(self) -> list[ButtonEvent]:
        with self._lock:
            return list(self._events)


class GpioButtonPanel(ButtonPanel):
    """The real thing, on a Raspberry Pi.

    ``RPi.GPIO`` is imported inside :meth:`_setup`, not at module scope, so
    this file imports cleanly on a laptop and in CI where the library does not
    exist and cannot be built.
    """

    def _setup(self) -> None:
        from RPi import GPIO

        GPIO.setmode(GPIO.BCM)
        GPIO.setwarnings(False)
        for ch in self._channels.values():
            if ch.spec.gpio is None:
                continue
            GPIO.setup(ch.spec.gpio, GPIO.IN, pull_up_down=GPIO.PUD_UP)

    def _teardown(self) -> None:
        try:
            from RPi import GPIO
        except ImportError:  # pragma: no cover
            return
        try:
            GPIO.cleanup()
        except Exception:  # noqa: BLE001 # pragma: no cover
            pass

    def _read_raw(self, pin: int) -> bool:
        from RPi import GPIO

        # LOW means pressed, because the pull-up holds the line high until the
        # button shorts it to ground. Inverted here, once.
        return GPIO.input(pin) == GPIO.LOW


class Clock:
    """A hand-cranked monotonic clock for tests. Thread-safe by virtue of
    the GIL and the fact that nothing here does I/O."""

    def __init__(self, start: float = 1000.0):
        self._t = float(start)
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self._t

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("a monotonic clock cannot go backwards")
        with self._lock:
            self._t += seconds
            return self._t


class FakeButtonPanel(ButtonPanel):
    """A panel whose pins are a dict you can poke, on a virtual clock.

    This is what makes the gesture layer testable. :meth:`advance` moves the
    clock, and :meth:`press` / :meth:`release` set raw levels; the same
    debounce and hold code runs as on hardware.
    """

    def __init__(self, specs: Iterable[ButtonSpec], **kwargs: object):
        virtual: Clock = kwargs.pop("clock", None) or Clock()  # type: ignore[assignment]
        # The parent stores ``clock.now`` as ``self._clock``. Store the object
        # itself under a *different* name, so advancing the virtual clock
        # actually moves the clock the debouncer reads.
        super().__init__(specs, clock=virtual.now, **kwargs)  # type: ignore[arg-type]
        self._virtual = virtual
        self._pins: dict[int, bool] = {
            s.gpio: False for s in self._specs.values() if s.gpio is not None
        }

    def _pin_for(self, button: Button) -> int:
        spec = self._specs.get(button)
        if spec is None or spec.gpio is None:
            raise ValueError(f"{button.value} has no GPIO bound in this panel")
        return spec.gpio

    def _read_raw(self, pin: int) -> bool:
        return self._pins.get(pin, False)

    def _setup(self) -> None:
        """No pins to claim."""

    def _teardown(self) -> None:
        """No pins to release."""

    def press(self, button: Button) -> None:
        """Press a button. Debounce still applies, as it must."""
        self._pins[self._pin_for(button)] = True

    def release(self, button: Button) -> None:
        self._pins[self._pin_for(button)] = False

    def bounce(self, button: Button, pulses: int = 3, width_s: float = 0.006) -> None:
        """Simulate contact chatter: ``pulses`` short pulses of ``width_s``.

        Each pulse is *shorter* than the debounce window, which is the whole
        point — real switch bounce is 1-20 ms and a 40 ms debounce exists
        exactly to swallow it.
        """
        pin = self._pin_for(button)
        for _ in range(pulses):
            self._pins[pin] = True
            self.advance(width_s)
            self.poll()
            self._pins[pin] = False
            self.advance(width_s)
            self.poll()

    def advance(self, seconds: float) -> list[ButtonEvent]:
        """Move the virtual clock forward, sampling the way the real loop does.

        Steps in :data:`POLL_INTERVAL_S` slices rather than jumping, because the
        real panel's poll thread samples every 4 ms and the debounce window
        starts when a change is *observed*, not when it happens. A single jump
        would let a change be seen for the first time at the far end of the
        window and the test would be measuring something the hardware never
        does.
        """
        out: list[ButtonEvent] = []
        remaining = float(seconds)
        if remaining < 0:
            raise ValueError("a monotonic clock cannot go backwards")
        while remaining > 0:
            step = min(POLL_INTERVAL_S, remaining)
            self._virtual.advance(step)
            out.extend(self.poll())
            remaining -= step
        return out

    def hold(self, button: Button, seconds: float) -> list[ButtonEvent]:
        """Press, hold for ``seconds``, release. Returns everything produced."""
        out: list[ButtonEvent] = []
        self.press(button)
        out.extend(self.advance(seconds))
        self.release(button)
        out.extend(self.advance(0.05))
        return out


def specs_from_config(
    gpio_buttons: dict[str, int],
    *,
    hold_ms: int,
    labels: dict[str, str] | None = None,
) -> list[ButtonSpec]:
    """Build :class:`ButtonSpec` objects from ``gpio_buttons`` and the config.

    Hold policy comes from :data:`kiosk.config.HOLD_REQUIRED_BUTTONS` via the
    caller; ABORT is excluded there and so gets ``hold_ms=0`` here. That
    asymmetry is the design, and it lives in the config module where it can be
    reviewed, rather than being spread across a hardware driver.
    """
    from .config import HOLD_REQUIRED_BUTTONS

    out: list[ButtonSpec] = []
    for name, pin in gpio_buttons.items():
        button = Button(name.upper())
        needs_hold = name.upper() in HOLD_REQUIRED_BUTTONS
        out.append(
            ButtonSpec(
                button=button,
                hold_ms=hold_ms if needs_hold else 0,
                gpio=pin,
                label=(labels or {}).get(name.upper(), button.value),
            )
        )
    return out


#: Panel legend, keyed by button. The wording is operator-facing and is also
#: what the arming screen shows under each key, so the physical panel and the
#: touchscreen never disagree about what a button does.
DEFAULT_LABELS: dict[str, str] = {
    Button.ABORT.value: "ABORT (instant)",
    Button.HOLD.value: "HOLD (hold)",
    Button.RETURN_HOME.value: "RETURN HOME (hold)",
    Button.PAUSE.value: "PAUSE (hold)",
    Button.RESUME.value: "RESUME (hold)",
    Button.START.value: "START (hold)",
}


__all__ = [
    "DEFAULT_LABELS",
    "HOLD_MARGIN_MS",
    "POLL_INTERVAL_S",
    "Button",
    "ButtonEvent",
    "ButtonPanel",
    "ButtonSpec",
    "Clock",
    "EventKind",
    "FakeButtonPanel",
    "GpioButtonPanel",
    "specs_from_config",
]
