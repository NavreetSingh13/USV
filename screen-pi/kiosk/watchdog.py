"""UI liveness watchdog: notice that the display is frozen, and restart it.

The gap this fills
------------------
Every ``try``/``except`` in the console assumes the exception arrives. But the
failure that actually strands a kiosk on a boat is a Tk call that never
returns — a blocking read on a dead input device, a font cache rebuild after
a card remount, a canvas redraw that walks a 50 000-point trail. No exception
is raised, so nothing catches it, and the console keeps its window, keeps
its event log frozen at the same millisecond, and keeps showing the boat's
last known position as though it were live.

That is the dangerous case, because it is *silently wrong*. An operator
looking at a frozen screen cannot tell it from a boat that has stopped
moving. So the UI publishes a heartbeat on every tick, and this module
watches the heartbeat from a thread that is deliberately outside the UI
thread, because anything inside the UI thread is exactly what is assumed to
be broken.

Two-stage response
------------------
1. **Rescue, in-process.** If the heartbeat is late but the supervisor can
   still see the process alive, it is a stall, not a crash. Refuse to let the
   operator act on a stale display and shout about it. This is the common
   case and restarting the process loses nothing.
2. **Restart, once the budget allows.** After ``ui_restart_max`` restarts
   inside ``restart_window_s``, the kiosk stops trying and says so loudly.
   A crash loop that respawns forever is how you end up with a boat
   supervised by a box that is not running, with a UI that *looks* fine
   because systemd restarted it so fast nobody noticed.

The heartbeat is a monotonic timestamp written by the UI thread, never a
counter. A counter that a wedged loop still increments is worthless; a
timestamp cannot be incremented by a thread that is not running.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum


class LivenessState(str, Enum):
    OK = "OK"
    LATE = "LATE"
    """The UI missed a tick. It may still be alive and merely slow."""

    STALLED = "STALLED"
    """Long past the watchdog threshold. The display is not showing live
    state and the operator must not be trusted to read the boat off it."""

    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    """Too many restarts in the window. The kiosk has stopped self-healing on
    purpose, and is saying so instead of pretending."""


#: Heartbeats are polled at this interval. Fast enough to notice a freeze
#: within a few seconds, slow enough not to be a busy loop on a Pi 3.
POLL_S = 0.5

#: A heartbeat is considered missing this many polls in a row before the
#: process is declared stalled. Two, not one: a single missed sample happens
#: when the OS deschedules the UI thread during a video decode, and that is
#: not a freeze.
MISSED_POLLS_FOR_STALL = 2


@dataclass(frozen=True)
class Liveness:
    """Snapshot for the UI and the log."""

    state: LivenessState
    last_beat_age_s: float
    beats: int
    restarts: int
    """Restarts *attempted* inside the current window, whether or not the
    process came back. Counting the attempts is what makes a crash loop
    visible."""

    reason: str = ""

    @property
    def healthy(self) -> bool:
        return self.state is LivenessState.OK

    def summary(self) -> str:
        if self.healthy:
            return f"UI alive ({self.last_beat_age_s:.1f}s since last frame)"
        return f"UI {self.state.value.lower()}: {self.reason or 'no heartbeat'}"

    def rows(self) -> list[tuple[str, str]]:
        return [
            ("UI liveness", self.state.value),
            ("Last frame", f"{self.last_beat_age_s:.1f} s ago"),
            ("Restarts in window", str(self.restarts)),
        ]


class Heartbeat:
    """The UI thread's side of the contract. One instance, passed to the UI.

    Deliberately tiny and lock-light. ``beat()`` is called from the UI tick
    every ``ui_refresh_ms``/1000 seconds, which for the console's default of
    200 ms is five times a second, so the lock is contended for nanoseconds
    and the cost is invisible next to a canvas redraw.
    """

    def __init__(self, clock: Callable[[], float] | None = None):
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._last = self._clock()
        self._count = 0

    def beat(self) -> None:
        """Declare the UI alive. Called from the UI thread only."""
        with self._lock:
            self._last = self._clock()
            self._count += 1

    @property
    def last_beat(self) -> float:
        with self._lock:
            return self._last

    @property
    def beats(self) -> int:
        with self._lock:
            return self._count


class LivenessWatchdog:
    """Watches a :class:`Heartbeat` and decides when the UI is a lost cause.

    ``on_stall`` is called once per stall detection with a human-readable
    reason. It is expected to be the thing that actually restarts the process
    (or refuses to). Keeping that decision outside lets the supervisor own
    process management and keeps this testable with a callback and a fake
    clock, no processes involved.
    """

    def __init__(
        self,
        heartbeat: Heartbeat,
        *,
        timeout_s: float = 8.0,
        restart_max: int = 5,
        window_s: float = 300.0,
        clock: Callable[[], float] | None = None,
        on_stall: Callable[[str, Liveness], None] | None = None,
        on_budget_exhausted: Callable[[str], None] | None = None,
    ):
        if timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if window_s <= 0:
            raise ValueError("window_s must be > 0")
        if restart_max < 0:
            raise ValueError("restart_max must be >= 0")
        if timeout_s > window_s:
            raise ValueError(
                f"timeout_s ({timeout_s}s) exceeds window_s ({window_s}s): a "
                f"stall would not be inside the window that defines a crash loop"
            )
        self._hb = heartbeat
        self._timeout_s = timeout_s
        self._restart_max = restart_max
        self._window_s = window_s
        self._clock = clock or time.monotonic
        self._on_stall = on_stall
        self._on_budget_exhausted = on_budget_exhausted
        self._restarts: deque[float] = deque()
        self._lock = threading.Lock()
        self._state = LivenessState.OK
        self._missed = 0
        self._notified_stall = False
        self._notified_exhausted = False
        self._last = Liveness(
            state=LivenessState.OK,
            last_beat_age_s=0.0,
            beats=0,
            restarts=0,
        )

    # -- bookkeeping ---------------------------------------------------------- #

    def _prune_locked(self, now: float) -> None:
        while self._restarts and now - self._restarts[0] > self._window_s:
            self._restarts.popleft()

    def record_restart(self, now: float | None = None) -> int:
        """Count a restart attempt. Returns the count inside the window.

        Called by the supervisor *before* it kills anything, so an attempt
        that fails to bring the UI back is still counted. A restart that
        succeeded and one that did not both count; a supervisor that only
        counted successes cannot see a boot loop.
        """
        at = self._clock() if now is None else now
        with self._lock:
            self._prune_locked(at)
            self._restarts.append(at)
            return len(self._restarts)

    @property
    def restarts_in_window(self) -> int:
        with self._lock:
            self._prune_locked(self._clock())
            return len(self._restarts)

    @property
    def budget_exhausted(self) -> bool:
        with self._lock:
            self._prune_locked(self._clock())
            return len(self._restarts) >= self._restart_max

    # -- the check -------------------------------------------------------------- #

    def check(self, now: float | None = None) -> Liveness:
        """One liveness evaluation. Safe to call from any thread, any rate."""
        at = self._clock() if now is None else now
        age = at - self._hb.last_beat
        stalled = age > self._timeout_s

        with self._lock:
            self._prune_locked(at)
            if stalled:
                self._missed += 1
            else:
                self._missed = 0

            if self._missed >= MISSED_POLLS_FOR_STALL:
                if self._restart_max == 0:
                    self._state = LivenessState.BUDGET_EXHAUSTED
                    reason = (
                        f"the UI has not drawn a frame for {age:.0f} s and "
                        f"restarts are disabled (ui_restart_max: 0) — the "
                        f"display is not showing live boat state"
                    )
                elif len(self._restarts) >= self._restart_max:
                    self._state = LivenessState.BUDGET_EXHAUSTED
                    reason = (
                        f"the UI has not drawn a frame for {age:.0f} s and "
                        f"{len(self._restarts)} restarts have already been "
                        f"attempted in the last {self._window_s:.0f} s — "
                        f"stopping so the failure is visible instead of "
                        f"looping. This display is not showing live boat state"
                    )
                else:
                    self._state = LivenessState.STALLED
                    reason = (
                        f"no frame drawn for {age:.0f} s (limit {self._timeout_s:.0f} s) "
                        f"— the display is not showing live boat state"
                    )
            elif stalled:
                self._state = LivenessState.LATE
                reason = f"last frame {age:.1f} s ago"
            else:
                self._state = LivenessState.OK
                reason = ""

            snapshot = Liveness(
                state=self._state,
                last_beat_age_s=age,
                beats=self._hb.beats,
                restarts=len(self._restarts),
                reason=reason,
            )
            self._last = snapshot

            # Notify once per episode, not once per poll. A UI that is down
            # for a minute produces 120 polls and must produce one message.
            if self._state is LivenessState.STALLED and not self._notified_stall:
                self._notified_stall = True
                notify_stall = True
            else:
                notify_stall = False
            if self._state is LivenessState.BUDGET_EXHAUSTED:
                notify_exhausted = not self._notified_exhausted
                self._notified_exhausted = True
            else:
                notify_exhausted = False
            if self._state in (LivenessState.OK, LivenessState.LATE):
                self._notified_stall = False
                self._notified_exhausted = False

        if notify_stall and self._on_stall is not None:
            self._on_stall(snapshot.reason, snapshot)
        if notify_exhausted and self._on_budget_exhausted is not None:
            self._on_budget_exhausted(snapshot.reason)
        return snapshot

    @property
    def status(self) -> Liveness:
        with self._lock:
            return self._last


class LivenessThread:
    """Runs :meth:`LivenessWatchdog.check` on a timer.

    Lives outside the UI thread on purpose — see the module docstring. The
    whole design fails if this ends up on the same thread as the heartbeat.
    """

    def __init__(
        self,
        watchdog: LivenessWatchdog,
        *,
        interval_s: float = POLL_S,
        on_state: Callable[[Liveness], None] | None = None,
    ):
        self._wd = watchdog
        self._interval = interval_s
        self._on_state = on_state
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._latest: Liveness | None = None
        self._checks = 0

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="screen-liveness", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                snap = self._wd.check()
            except Exception:  # noqa: BLE001 — never die on a bad heartbeat
                self._stop.wait(self._interval)
                continue
            with self._lock:
                self._latest = snap
                self._checks += 1
            if self._on_state is not None:
                try:
                    self._on_state(snap)
                except Exception:  # noqa: BLE001
                    pass
            self._stop.wait(self._interval)

    @property
    def latest(self) -> Liveness | None:
        with self._lock:
            return self._latest

    @property
    def checks(self) -> int:
        with self._lock:
            return self._checks


@dataclass
class RestartDecision:
    """What the supervisor should do, and why. Returned, not performed, so the
    policy is a value that can be logged and asserted on."""

    should_restart: bool
    reason: str
    restarts_in_window: int
    waited_s: float = 0.0


class RestartPolicy:
    """Backoff and the crash-loop ceiling, as a pure function of the watchdog.

    Extracted from the supervisor so the "how many times may this thing try
    before it admits defeat" question has one answer, in one place, that is
    covered by tests rather than inferred from reading a main loop.
    """

    def __init__(
        self,
        watchdog: LivenessWatchdog,
        *,
        backoff_s: float = 3.0,
    ):
        if backoff_s < 0:
            raise ValueError("backoff_s must be >= 0")
        self._wd = watchdog
        self._backoff_s = backoff_s

    def decide(self, liveness: Liveness) -> RestartDecision:
        n = liveness.restarts
        if liveness.state is LivenessState.BUDGET_EXHAUSTED:
            return RestartDecision(
                should_restart=False,
                reason=(
                    f"restart budget exhausted ({n} attempts) — the kiosk is "
                    f"staying down so the failure is visible"
                ),
                restarts_in_window=n,
            )
        if liveness.state is not LivenessState.STALLED:
            return RestartDecision(
                should_restart=False,
                reason="",
                restarts_in_window=n,
            )
        # Linear backoff, capped. 3 s, 6 s, 9 s … 30 s. Off-by-one on purpose:
        # the *first* attempt already waits one interval, so a UI that dies
        # instantly gets a moment before being tried again, rather than
        # respawning into a crash with no pause at all.
        waited = min(30.0, self._backoff_s * max(1, n + 1))
        return RestartDecision(
            should_restart=True,
            reason=f"UI stalled: {liveness.reason}",
            restarts_in_window=n,
            waited_s=waited,
        )


__all__ = [
    "MISSED_POLLS_FOR_STALL",
    "POLL_S",
    "Heartbeat",
    "Liveness",
    "LivenessState",
    "LivenessThread",
    "LivenessWatchdog",
    "RestartDecision",
    "RestartPolicy",
]
