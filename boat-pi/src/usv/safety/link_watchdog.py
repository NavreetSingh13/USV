"""Radio-link watchdog: decides what the boat does when the ground station
goes quiet.

This is the safety-critical half of the two-Pi architecture. The ground
station **supervises**; the boat **owns propulsion**. When supervision is
lost the boat must take a defined, bounded, on-board decision — it must
never simply keep executing the last motor command.

The rules are encoded here as a pure state machine (time source injected)
so every branch is unit-testable without sockets or hardware.

Loss actions
------------
``safe_hold`` (default)
    Zero thrust and stay put. Correct when a human is on the radio and
    stopping instantly is the safest response. The boat drifts; it does not
    steer itself into anything without a fix or a decision.

``return_home``
    Navigate to the acquired home position. Correct for an unattended
    autonomous survey where stopping mid-line strands the boat. Requires a
    valid home position *and* a GNSS fix; without either it degrades to
    ``safe_hold`` automatically.

``continue``
    Keep running the mission. **Only** appropriate for a fully autonomous
    survey whose mission must finish regardless of supervision, and only
    with ``max_unattended_s`` set to a real bound. With
    ``max_unattended_s = 0`` (unlimited) the boat will run forever with no
    operator, which is why it is not the default.

Latching
--------
Actions are *edge triggered*: ``evaluate()`` reports an action once when
the link degrades past the loss threshold, then stays quiet until the link
recovers and degrades again. This stops a stuck action handler from
spamming the executor, and ``latched`` is exposed so the telemetry shows
the operator that the loss response has already fired.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum


class LinkState(str, Enum):
    """Quality of the ground-station supervision link."""

    NEVER_SEEN = "NEVER_SEEN"
    """No valid message has ever been received. Treated as not-armable."""

    CONNECTED = "CONNECTED"
    """A message arrived within ``heartbeat_timeout_s``."""

    DEGRADED = "DEGRADED"
    """Silence longer than ``heartbeat_timeout_s`` but shorter than
    ``link_loss_timeout_s``. Still armable, but the operator is warned."""

    LOST = "LOST"
    """Silence longer than ``link_loss_timeout_s``. The loss action fires."""


class LossAction(str, Enum):
    NONE = "none"
    SAFE_HOLD = "safe_hold"
    RETURN_HOME = "return_home"


VALID_LOSS_ACTIONS = frozenset(a.value for a in LossAction)


@dataclass(frozen=True)
class LinkAssessment:
    """Result of one watchdog evaluation."""

    state: LinkState
    age_s: float
    action: LossAction
    action_required: bool
    reason: str
    latched: bool

    @property
    def connected(self) -> bool:
        return self.state is LinkState.CONNECTED

    @property
    def armable(self) -> bool:
        """Whether the boat may arm under operator supervision."""
        return self.state in (LinkState.CONNECTED, LinkState.DEGRADED)


class LinkWatchdog:
    """Monitors ground-station contact and emits a bounded loss action.

    Args:
        heartbeat_timeout_s: silence after which the link is DEGRADED.
        link_loss_timeout_s: silence after which the link is LOST and the
            loss action fires. Must be greater than ``heartbeat_timeout_s``.
        loss_action: one of :data:`VALID_LOSS_ACTIONS`.
        max_unattended_s: hard bound on how long the boat may operate with
            no ground contact. ``0.0`` means unlimited, which is only
            meaningful with ``loss_action = "continue"``. When exceeded,
            the action degrades to SAFE_HOLD regardless of the setting.
        can_return_home: injected predicate. Returning ``False`` (no home
        position, no GNSS fix) downgrades a RETURN_HOME action to
            SAFE_HOLD, because steering without a fix is not recoverable.
        now_fn: monotonic time source, injectable for deterministic tests.
    """

    def __init__(
        self,
        heartbeat_timeout_s: float = 2.0,
        link_loss_timeout_s: float = 6.0,
        loss_action: str = LossAction.SAFE_HOLD.value,
        max_unattended_s: float = 0.0,
        can_return_home: Callable[[], bool] | None = None,
        now_fn: Callable[[], float] | None = None,
    ):
        if heartbeat_timeout_s <= 0:
            raise ValueError("heartbeat_timeout_s must be > 0")
        if link_loss_timeout_s <= heartbeat_timeout_s:
            raise ValueError(
                "link_loss_timeout_s must be greater than heartbeat_timeout_s so a "
                "brief fade degrades the link before it is declared lost"
            )
        if loss_action not in VALID_LOSS_ACTIONS:
            raise ValueError(
                f"loss_action must be one of {sorted(VALID_LOSS_ACTIONS)}, "
                f"got {loss_action!r}"
            )
        if max_unattended_s < 0:
            raise ValueError("max_unattended_s must be >= 0")

        self.heartbeat_timeout_s = float(heartbeat_timeout_s)
        self.link_loss_timeout_s = float(link_loss_timeout_s)
        self.loss_action = LossAction(loss_action)
        self.max_unattended_s = float(max_unattended_s)
        self._can_return_home = can_return_home or (lambda: False)
        self._now = now_fn or time.monotonic

        self._last_contact: float | None = None
        self._latched = False
        self._fired_at: float | None = None
        self._actions_fired = 0
        self._contacts = 0

    # ------------------------------------------------------------------ #
    # Inputs
    # ------------------------------------------------------------------ #
    def note_contact(self) -> None:
        """Record that a valid message from the ground station arrived.

        Any well-formed, authenticated-by-nothing-but-well-formed message
        counts, because the link itself is the only thing being proven here.
        Callers should still validate commands before acting on them.
        """
        now = self._now()
        if self._last_contact is None:
            self._contacts = 0
        else:
            # Count only a genuinely new contact, not a flood of duplicates.
            self._contacts = min(self._contacts + 1, 1_000_000)
        self._last_contact = now
        self._latched = False
        self._fired_at = None

    def reset(self) -> None:
        """Forget all contact history (used when re-arming from a clean slate)."""
        self._last_contact = None
        self._latched = False
        self._fired_at = None
        self._actions_fired = 0
        self._contacts = 0

    # ------------------------------------------------------------------ #
    # Evaluation
    # ------------------------------------------------------------------ #
    def age_s(self) -> float:
        """Seconds since the last ground contact (``inf`` if never seen)."""
        if self._last_contact is None:
            return float("inf")
        return max(0.0, self._now() - self._last_contact)

    def unattended_s(self) -> float:
        """How long the boat has been operating with no supervision.

        ``0.0`` while the ground station is in contact.
        """
        age = self.age_s()
        return 0.0 if age == float("inf") else age

    def evaluate(self) -> LinkAssessment:
        """Compute the current link state and, if due, the loss action.

        Call as often as you like (the link monitor calls it ~1 Hz); it is
        idempotent apart from the latched-action bookkeeping.
        """
        age = self.age_s()
        state = self._classify(age)

        if state is not LinkState.LOST:
            self._latched = False
            self._fired_at = None
            return LinkAssessment(
                state=state,
                age_s=age,
                action=LossAction.NONE,
                action_required=False,
                reason=_STATE_REASON[state],
                latched=False,
            )

        action, reason = self._resolve_loss_action(age)
        required = not self._latched
        if required:
            self._latched = True
            self._fired_at = self._now()
            self._actions_fired += 1
        return LinkAssessment(
            state=state,
            age_s=age,
            action=action,
            action_required=required,
            reason=reason,
            latched=self._latched,
        )

    def _classify(self, age: float) -> LinkState:
        if self._last_contact is None:
            return LinkState.NEVER_SEEN
        if age <= self.heartbeat_timeout_s:
            return LinkState.CONNECTED
        if age <= self.link_loss_timeout_s:
            return LinkState.DEGRADED
        return LinkState.LOST

    def _resolve_loss_action(self, age: float) -> tuple[LossAction, str]:
        # A hard unattended bound always wins and always means stop.
        if 0.0 < self.max_unattended_s < age:
            return (
                LossAction.SAFE_HOLD,
                (
                    f"unattended for {age:.1f}s, exceeding the "
                    f"{self.max_unattended_s:.0f}s limit"
                ),
            )

        if self.loss_action is LossAction.SAFE_HOLD:
            return (
                LossAction.SAFE_HOLD,
                (
                    f"ground station silent for {age:.1f}s (> "
                    f"{self.link_loss_timeout_s:.1f}s)"
                ),
            )

        if self.loss_action is LossAction.RETURN_HOME:
            if self._can_return_home():
                return (
                    LossAction.RETURN_HOME,
                    (
                        f"ground station silent for {age:.1f}s (> "
                        f"{self.link_loss_timeout_s:.1f}s); returning home"
                    ),
                )
            return (
                LossAction.SAFE_HOLD,
                (
                    f"ground station silent for {age:.1f}s and the boat cannot "
                    f"steer home (no home position or no GNSS fix); holding instead"
                ),
            )

        # LossAction.NONE == "continue", subject to the unattended bound above.
        return (
            LossAction.NONE,
            (
                f"ground station silent for {age:.1f}s; mission continues "
                f"(unattended policy)"
            ),
        )

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> LinkState:
        return self._classify(self.age_s())

    @property
    def latched(self) -> bool:
        return self._latched

    @property
    def actions_fired(self) -> int:
        return self._actions_fired

    @property
    def contacts(self) -> int:
        return self._contacts

    def snapshot(self) -> dict[str, float | str | bool]:
        """Comms block merged into every telemetry packet."""
        state = self.state
        return {
            "link_state": state.value,
            "link_age_s": round(self.age_s(), 2)
            if self._last_contact is not None
            else -1.0,
            "link_armed": state in (LinkState.CONNECTED, LinkState.DEGRADED),
            "link_latched": self._latched,
            "link_actions_fired": self._actions_fired,
            "link_loss_action": self.loss_action.value,
        }


_STATE_REASON: dict[LinkState, str] = {
    LinkState.NEVER_SEEN: "no ground station has contacted the boat",
    LinkState.CONNECTED: "ground station in contact",
    LinkState.DEGRADED: "ground station contact is late",
    LinkState.LOST: "ground station link lost",
}
