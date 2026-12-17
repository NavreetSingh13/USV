"""The arming interlock: a state machine that stands between the operator and
the boat's thrusters.

Why this exists
---------------
On the boat Pi, ``require_link_before_arm`` already refuses to arm without a
ground station. That is the *radio* half of the safety argument. This is the
*human* half: nothing prevents an operator from sending START because a
touched screen, a splash, a child, or a gloved hand landed on the right
pixels at the wrong moment. START arms two 50 A thrusters on a boat that may
be 1 km away and out of sight.

So START is not a button. It is a gesture, and the gesture is a state
machine with a clock on it, where the safe state is the default and the
dangerous state is only reachable by holding still on purpose.

    IDLE ──hold arm_hold_ms──► ARMING ──arm_countdown_s──► ARMED
      ▲                          │  ▲                          │
      └──── release / cancel ────┘  └──── cancel ────────────┘
      │
      └── any HOLD / ABORT / RETURN_HOME / link loss / operator
          disengages everything, from every state

Four deliberate design choices
-----------------------------
* **One-shot.** A completed arm gesture arms once and the machine returns to
  IDLE. You cannot hold a button down and have the boat launch every few
  seconds. Holding to keep a boat armed is exactly the behaviour that gets
  somebody hurt.
* **Release cancels a hold, not a completed gesture.** Letting go during
  the hold window goes back to IDLE; the gesture has to be completed, not
  started. Once the hold completes, the visible countdown runs to zero and
  arms unless the operator cancels with a safety control.
* **The countdown is cancellable and visible.** It is a window in which to
  see the survey area, and in which pressing HOLD/ABORT/RETURN_HOME (or a
  safety event) stops everything. It is not a fake delay.
* **Non-START commands never need the interlock.** HOLD, ABORT and
  RETURN_HOME are always available, from every state, with no gate. A safety
  interlock that can withhold the stop command is worse than no interlock.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum


class ArmPhase(str, Enum):
    """Where the interlock is in the gesture."""

    IDLE = "IDLE"
    """Nothing pending. The safe default, and the state the machine rests in."""

    ARMING = "ARMING"
    """The arm control is held. A progress indicator is filling. Let go to
    cancel."""

    READY = "READY"
    """The hold completed. The operator has ``arm_countdown_s`` to press START
    early, tap CANCEL, or change their mind. If the countdown runs out the arm
    fires on its own — the hold already happened deliberately."""

    ARMED = "ARMED"
    """START has been sent and acknowledged by the boat. Latched until an
    explicit DISARM, or any safety event."""
    BLOCKED = "BLOCKED"
    """The gesture completed but a precondition is missing — no link, no
    mission loaded, stale telemetry. The operator is told which one."""


#: Human-readable reason for each block, so the UI never has to guess a string.
class ArmBlock(str, Enum):
    NO_LINK = "NO_LINK"
    LINK_STALE = "LINK_STALE"
    NO_MISSION = "NO_MISSION"
    TELEMETRY_STALE = "TELEMETRY_STALE"
    ALARM = "ALARM"
    LINK_MARGIN = "LINK_MARGIN"


#: Phrase shown under the arm control for each block. These are operator-facing,
#: so they say what to *do*, not what a field is called.
BLOCK_ADVICE: dict[str, str] = {
    ArmBlock.NO_LINK.value: "No radio contact with the boat. Check both Pi's HaLow link.",
    ArmBlock.LINK_STALE.value: "Telemetry has stopped. The boat is not reporting; do not arm blind.",
    ArmBlock.NO_MISSION.value: "No mission loaded. Upload a track before arming.",
    ArmBlock.TELEMETRY_STALE.value: "Telemetry is too old to trust. Wait for a fresh position.",
    ArmBlock.ALARM.value: "The boat has raised an alarm. Read the event log before arming.",
    ArmBlock.LINK_MARGIN.value: "Link margin is too low to supervise safely. Get closer.",
}

#: Order matters: the first blocking condition found is the one reported, and
#: this runs most-fundamental first, so the operator is told about the missing
#: link rather than the mission that they have not uploaded yet.
BLOCK_PRIORITY: tuple[str, ...] = (
    ArmBlock.NO_LINK.value,
    ArmBlock.LINK_STALE.value,
    ArmBlock.TELEMETRY_STALE.value,
    ArmBlock.ALARM.value,
    ArmBlock.LINK_MARGIN.value,
    ArmBlock.NO_MISSION.value,
)


@dataclass
class ArmStats:
    """Counters for the event log. A survey that armed nine times because the
    operator kept changing their mind is worth noticing, and a link that was
    down four times before the arm is worth knowing about too."""

    fires: int = 0
    cancels: int = 0
    blocks: int = 0
    block_reasons: dict[str, int] = field(default_factory=dict)

    def record_block(self, block: str) -> None:
        self.blocks += 1
        self.block_reasons[block] = self.block_reasons.get(block, 0) + 1

    def rows(self) -> list[tuple[str, str]]:
        return [
            ("Arms", str(self.fires)),
            ("Arm gestures cancelled", str(self.cancels)),
            ("Blocked attempts", str(self.blocks)),
        ]


@dataclass(frozen=True)
class ArmStatus:
    """Snapshot for the UI. Immutable so a tick cannot be half-updated."""

    phase: ArmPhase
    hold_progress: float = 0.0
    """0.0-1.0 through the arm hold. The UI draws this as a filling arc, so the
    operator can see the gesture is registering *while* they are holding it —
    a delay with no feedback reads as a broken button."""

    countdown_remaining_s: float = 0.0
    block: str = ""
    """What actually stopped the last attempt. Empty while an arm is fine."""

    block_advice: str = ""
    armed: bool = False
    mission_id: str = ""
    blocking_now: str = ""
    """What would stop the *next* arm, whether or not the operator has tried.

    ``block`` answers "what happened"; this answers "what would happen if you
    pressed now". Both are needed and they are not the same: with a mission
    not yet loaded, ``block`` is empty right up until the operator's first
    attempt, and a display that only knows about ``block`` tells them nothing
    until they press — so the first thing they learn is that the button does
    nothing. Filled from the same :meth:`ArmGate._current_block` the gate
    itself consults, so the reason shown and the reason enforced cannot drift.
    """

    def button_label(self) -> str:
        if self.phase is ArmPhase.ARMING:
            return f"HOLD TO ARM... {self.hold_progress * 100:.0f}%"
        if self.phase is ArmPhase.READY:
            return f"ARM IN {self.countdown_remaining_s:.0f}"
        if self.phase is ArmPhase.ARMED:
            return "ARMED"
        if self.phase is ArmPhase.BLOCKED:
            return "CANNOT ARM"
        return "HOLD TO ARM"

    def can_start(self) -> bool:
        return self.phase is ArmPhase.READY

    def can_arm(self) -> bool:
        """True when a fresh hold would complete and fire.

        Unlike :meth:`can_start`, which asks "is the gesture finished", this
        asks "is arming possible at all" — the question a display needs in
        order to explain itself before the operator tries.
        """
        return not self.blocking_now

    @property
    def blocked_advice(self) -> str:
        """What to do about whichever block applies, attempted or not."""
        return self.block_advice or BLOCK_ADVICE.get(self.blocking_now, "")


class ArmGate:
    """The interlock. Thread-safe: the UI thread presses, the health thread
    watches, and the link thread can veto at any moment.

    The gesture, in full:

    1. ``press()`` — the arm control goes down. Refused outright (and reported
       as :class:`ArmPhase.BLOCKED`) if any precondition is missing.
    2. Hold for ``arm_hold_s``. The UI calls ``tick()`` while held, and
       ``hold_progress`` climbs so the operator can see the gesture landing.
    3. On completion, the machine enters :class:`ArmPhase.READY` for
       ``countdown_s``. During the countdown the operator may press START
       early, or cancel with any safety control. Releasing the arm control
       after the hold has completed does **not** cancel: the gesture is
       already finished and the countdown is the visible final window. If the
       countdown runs out, the arm fires on its own.
       ``countdown_s == 0`` fires immediately on the completed hold, which is
       what ``arm_countdown_s: 0`` in the config asks for.
    4. :class:`ArmPhase.ARMED`. One-shot: the gesture must be repeated to arm
       again, so a held button cannot relaunch the boat repeatedly.

    All time goes through ``clock``, which is ``time.monotonic`` in production
    and an injected fake in tests. Nothing here reads wall time — a clock jump
    from NTP, or a GPS fix correcting itself backwards, must not be able to
    complete a half-made arming gesture.
    """

    def __init__(
        self,
        *,
        arm_hold_ms: int = 1500,
        countdown_s: float = 3.0,
        enabled: bool = True,
        clock: Callable[[], float] | None = None,
        on_fire: Callable[[], None] | None = None,
        on_block: Callable[[str, str], None] | None = None,
    ):
        if arm_hold_ms < 0:
            raise ValueError("arm_hold_ms must be >= 0")
        if countdown_s < 0:
            raise ValueError("countdown_s must be >= 0")
        self._arm_hold_s = arm_hold_ms / 1000.0
        self._countdown_s = countdown_s
        self._enabled = enabled
        self._clock = clock or time.monotonic
        self._on_fire = on_fire
        self._on_block = on_block
        self._lock = threading.Lock()
        self._phase = ArmPhase.IDLE
        self._pressed_at: float | None = None
        self._hold_started_at: float | None = None
        self._ready_deadline: float | None = None
        self._block = ""
        self._mission_id = ""
        self._blocks: tuple[str, ...] = ()
        self._stats = ArmStats()
        # Callbacks are invoked by _notify_pending() with the lock released,
        # never from inside a locked section. See _fire_locked.
        self._fire_pending = False
        # The block *name*, not a flag. _notify_pending() hands this straight to
        # on_block, and a bool would arrive there as a literal True — a
        # callback that renders the reason to the operator, or logs it, would
        # report "True" as the reason the boat is disarmed.
        self._block_pending = ""
        self._block_advice = ""

    # -- preconditions ------------------------------------------------------ #

    def set_blocks(self, *blocks: str) -> None:
        """Publish the current blocking conditions.

        Called by the supervisor each tick with whatever is currently wrong
        (no link, stale telemetry, no mission, …). Empty tuple means clear. A
        condition that appears *while already armed* does not disarm — the
        boat's own watchdog owns that, and disarming the interlock from the
        screen would be a second, worse failsafe.
        """
        known = {b.value for b in ArmBlock}
        unknown = [b for b in blocks if b not in known]
        if unknown:
            raise ValueError(f"unknown arm block(s): {unknown}; known: {sorted(known)}")
        with self._lock:
            self._blocks = tuple(blocks)

    def set_mission(self, mission_id: str) -> None:
        with self._lock:
            self._mission_id = mission_id or ""

    def _current_block(self) -> str:
        for name in BLOCK_PRIORITY:
            if name in self._blocks:
                return name
        return ""

    # -- the gesture -------------------------------------------------------- #

    def press(self) -> ArmStatus:
        """The arm control went down. Returns the resulting status.

        Pressing while ARMED is a no-op: the interlock is one-shot, and a
        second press is almost certainly a mis-touch on a display that is
        still showing an ARM button.
        """
        with self._lock:
            status = self._press_locked()
        self._notify_pending()
        return status

    def _press_locked(self) -> ArmStatus:
        self._expire_locked()
        if not self._enabled or self._phase is ArmPhase.ARMED:
            return self._status_locked()
        block = self._current_block()
        if block:
            self._phase = ArmPhase.BLOCKED
            self._block = block
            self._pressed_at = None
            self._hold_started_at = None
            # Counted here as well as at hold-completion, so the log shows
            # "the operator tried to arm four times while the link was
            # down", which is exactly the thing worth knowing afterwards.
            self._record_block_locked(block)
            self._queue_block_locked(block)
            return self._status_locked()
        self._pressed_at = self._clock()
        self._hold_started_at = None
        self._ready_deadline = None
        self._block = ""
        self._phase = ArmPhase.ARMING
        return self._status_locked()

    def release(self) -> ArmStatus:
        """The arm control came up.

        Releasing during the hold cancels it. Releasing after the hold has
        completed leaves the countdown running: the gesture is done, and the
        operator's last chance to stop is an explicit safety control, not the
        act of lifting their finger after the hold timer elapsed.
        """
        with self._lock:
            status = self._release_locked()
        self._notify_pending()
        return status

    def _release_locked(self) -> ArmStatus:
        self._expire_locked()
        self._pressed_at = None
        self._hold_started_at = None
        if self._phase is ArmPhase.ARMING:
            self._phase = ArmPhase.IDLE
            self._stats.cancels += 1
        return self._status_locked()

    def tick(self) -> ArmStatus:
        """Advance the gesture. Called from the UI's periodic tick.

        The hold completing here rather than in ``press`` is what makes the
        gesture duration *actually measured* rather than assumed: the operator
        has genuinely held it for ``arm_hold_s`` of real time.
        """
        with self._lock:
            status = self._tick_locked()
        self._notify_pending()
        return status

    def _tick_locked(self) -> ArmStatus:
        self._expire_locked()
        if self._phase is ArmPhase.ARMING and self._hold_started_at is None:
            self._hold_started_at = self._clock()
        if self._phase is ArmPhase.ARMING and self._hold_started_at is not None:
            held = self._clock() - self._hold_started_at
            if held >= self._arm_hold_s:
                self._complete_hold_locked()
        return self._status_locked()

    def _complete_hold_locked(self) -> None:
        """The hold is done. Re-check blocks: a link can die during the hold."""
        block = self._current_block()
        if block:
            self._phase = ArmPhase.BLOCKED
            self._block = block
            self._pressed_at = None
            self._hold_started_at = None
            self._queue_block_locked(block)
            self._record_block_locked(block)
            return
        if self._countdown_s > 0:
            # READY's deadline is the countdown, and reaching it *fires*.
            self._phase = ArmPhase.READY
            self._ready_deadline = self._clock() + self._countdown_s
        else:
            self._fire_locked()

    def confirm(self) -> ArmStatus:
        """The countdown reached zero, or the operator pressed START early.

        The early press is allowed deliberately: the countdown exists to give
        a last look, and an operator who is sure should not have to wait.
        """
        with self._lock:
            status = self._confirm_locked()
        self._notify_pending()
        return status

    def _confirm_locked(self) -> ArmStatus:
        if self._phase is not ArmPhase.READY:
            return self._status_locked()
        block = self._current_block()
        if block:
            self._phase = ArmPhase.BLOCKED
            self._block = block
            self._ready_deadline = None
            self._queue_block_locked(block)
            return self._status_locked()
        self._fire_locked()
        return self._status_locked()

    def _fire_locked(self) -> None:
        """Enter ARMED and *schedule* the notification.

        The callback is deliberately not invoked here. This method always runs
        with ``self._lock`` held, and the only thing a sensible ``on_fire``
        does is come back and disarm — ``threading.Lock`` is not reentrant, so
        calling it under the lock deadlocks the UI thread forever. On the
        shipped default of ``arm_countdown_s: 0`` that is every single arm:
        the kiosk would freeze the moment the operator armed, holding a boat
        that believes it is under supervision.

        So the fire is recorded and :meth:`_notify_pending` delivers it once
        the lock has been released.
        """
        self._phase = ArmPhase.ARMED
        self._block = ""
        self._pressed_at = None
        self._hold_started_at = None
        self._ready_deadline = None
        self._stats.fires += 1
        self._fire_pending = True

    def _queue_block_locked(self, block: str) -> None:
        """Record a block for :meth:`_notify_pending` to deliver."""
        self._block_pending = block
        self._block_advice = BLOCK_ADVICE.get(block, "")

    def _notify_pending(self) -> None:
        """Deliver a scheduled ``on_fire``, outside the lock.

        Also covers ``on_block``, for the same reason: a block callback that
        wants to log, or to touch the gate, would otherwise be one re-entrant
        call away from the same freeze.

        A notification is delivered only if the state that justified it still
        holds. The gap between scheduling and delivering is real — another
        thread can arm-stop in it — and a fire that has been overtaken by a
        HOLD or an ABORT must not go out as a START. Recalling "the operator
        asked it to stop, and the boat started anyway" is the one report that
        makes the whole interlock untrustworthy, so the delivery is re-checked
        rather than assumed.
        """
        with self._lock:
            if not self._fire_pending and not self._block_pending:
                return
            fire, fire_cb = self._fire_pending, self._on_fire
            block, block_advice, block_cb = (
                self._block_pending,
                self._block_advice,
                self._on_block,
            )
            self._fire_pending = False
            self._block_pending = ""
            self._block_advice = ""
            # Re-check under the lock, now that we are about to act. Written as
            # assignments rather than `fire = fire and <bool>`, because `and`
            # yields its last operand: that would hand on_block the bool True
            # in place of the block name it is supposed to report.
            if self._phase is not ArmPhase.ARMED:
                fire = False
            if self._phase is not ArmPhase.BLOCKED:
                block = ""
        if block_cb is not None and block:
            block_cb(block, block_advice)
        if fire_cb is not None and fire:
            fire_cb()

    def _expire_locked(self) -> None:
        """Advance READY's countdown, and rescue an abandoned ARMING.

        Reaching the end of the countdown is a *fire*, not a lapse: the
        operator already completed the hold, and the countdown is the window
        they were given to change their mind. Silently dropping back to IDLE
        here would make ``arm_countdown_s`` mean the opposite of what the
        config file says it means.
        """
        if self._phase is ArmPhase.READY and self._ready_deadline is not None:
            if self._clock() >= self._ready_deadline:
                self._fire_locked()
        if self._phase is ArmPhase.ARMING and self._pressed_at is not None:
            # Guard the threshold: with a zero hold there is no such thing as
            # an abandoned press, and a 0.0 threshold would reset every press
            # on the very next tick, so the hold could never complete at all.
            if self._arm_hold_s > 0 and (
                self._clock() - self._pressed_at > self._arm_hold_s * 3.0
            ):
                # Pressed and then abandoned with no tick arriving at all. The
                # UI is wedged; do not sit half-armed waiting for a UI that is
                # not coming back.
                self._phase = ArmPhase.IDLE
                self._pressed_at = None
                self._hold_started_at = None
                self._stats.cancels += 1

    def _record_block_locked(self, block: str) -> None:
        self._stats.record_block(block)

    def _status_locked(self) -> ArmStatus:
        now = self._clock()
        progress = 0.0
        if self._phase is ArmPhase.ARMING and self._hold_started_at is not None:
            if self._arm_hold_s > 0:
                progress = min(1.0, (now - self._hold_started_at) / self._arm_hold_s)
            else:
                progress = 1.0
        remaining = 0.0
        if self._phase is ArmPhase.READY and self._ready_deadline is not None:
            remaining = max(0.0, self._ready_deadline - now)
        return ArmStatus(
            phase=self._phase,
            hold_progress=progress,
            countdown_remaining_s=remaining,
            block=self._block,
            block_advice=BLOCK_ADVICE.get(self._block, ""),
            armed=self._phase is ArmPhase.ARMED,
            mission_id=self._mission_id,
            blocking_now=self._current_block(),
        )

    # -- safety events -------------------------------------------------------- #

    def disengage(self, why: str = "") -> ArmStatus:
        """A safety event: HOLD, ABORT, RETURN_HOME, link loss.

        Drops out of any pre-armed phase back to IDLE. Does *not* clear ARMED —
        once the boat is armed, disarming is the boat's business via an
        explicit command, and the screen's job is to have said stop.

        ``why`` is taken for the call site's benefit; the event log is written
        by the caller, which knows the button or the link state that caused it.
        """
        del why
        with self._lock:
            # ARMED whose start has already been announced is the boat's
            # business to end. ARMED whose start is still sitting in
            # ``_fire_pending`` has not left the kiosk at all, so nothing has
            # been told to the boat: a HOLD there cancels it outright. Leaving
            # it ARMED would show the operator a boat that is away and under
            # way when no command was ever sent.
            announced = self._phase is ArmPhase.ARMED and not self._fire_pending
            if not announced and self._phase is not ArmPhase.IDLE:
                self._phase = ArmPhase.IDLE
                self._stats.cancels += 1
            self._pressed_at = None
            self._hold_started_at = None
            self._ready_deadline = None
            # Overtake anything already scheduled: a safety stop wins.
            self._fire_pending = False
            self._block_pending = ""
            self._block_advice = ""
            return self._status_locked()

    def disarm(self) -> ArmStatus:
        """Explicit, deliberate un-arm. The only way out of ARMED from here."""
        with self._lock:
            self._phase = ArmPhase.IDLE
            self._pressed_at = None
            self._hold_started_at = None
            self._ready_deadline = None
            self._block = ""
            self._fire_pending = False
            self._block_pending = ""
            self._block_advice = ""
            return self._status_locked()

    @property
    def status(self) -> ArmStatus:
        with self._lock:
            return self._status_locked()

    @property
    def armed(self) -> bool:
        with self._lock:
            return self._phase is ArmPhase.ARMED

    @property
    def fire_count(self) -> int:
        with self._lock:
            return self._stats.fires

    @property
    def cancel_count(self) -> int:
        with self._lock:
            return self._stats.cancels

    def stats(self) -> ArmStats:
        with self._lock:
            return replace(self._stats, block_reasons=dict(self._stats.block_reasons))


__all__ = [
    "BLOCK_ADVICE",
    "BLOCK_PRIORITY",
    "ArmBlock",
    "ArmGate",
    "ArmPhase",
    "ArmStats",
    "ArmStatus",
]
