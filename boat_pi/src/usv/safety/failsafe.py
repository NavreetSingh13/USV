"""Failsafe state machine.

Implements the full mission lifecycle state machine with deterministic
transitions per the design spec:
    INIT -> SELF_TEST -> READY -> MISSION_LOADED -> HOME_ACQUIRING
         -> ARMED -> RUNNING -> {PAUSED, DEGRADED, FAILSAFE}
         -> RETURNING_HOME -> SAFE_HOLD -> COMPLETED|ABORTED|SHUTDOWN

This module owns *state transitions only*; it does not directly drive
hardware. The mission executor/application observes this state and reacts
(e.g., zeroing thrust) — keeping safety logic decoupled from control.
"""

from __future__ import annotations

from collections.abc import Callable

from usv.models import FaultSeverity, VehicleState

_ALLOWED_TRANSITIONS: dict[VehicleState, set[VehicleState]] = {
    VehicleState.INIT: {VehicleState.SELF_TEST, VehicleState.ABORTED},
    VehicleState.SELF_TEST: {VehicleState.READY, VehicleState.ABORTED},
    VehicleState.READY: {
        VehicleState.MISSION_LOADED,
        VehicleState.HOME_ACQUIRING,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.MISSION_LOADED: {
        VehicleState.MISSION_VALIDATED,
        VehicleState.HOME_ACQUIRING,
        VehicleState.READY,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.MISSION_VALIDATED: {
        VehicleState.HOME_ACQUIRING,
        VehicleState.READY,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.HOME_ACQUIRING: {
        VehicleState.ARMED,
        VehicleState.MISSION_LOADED,
        VehicleState.READY,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.ARMED: {
        VehicleState.RUNNING,
        VehicleState.READY,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.RUNNING: {
        VehicleState.PAUSED,
        VehicleState.DEGRADED,
        VehicleState.FAILSAFE,
        VehicleState.RETURNING_HOME,
        VehicleState.COMPLETED,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.PAUSED: {
        VehicleState.RUNNING,
        VehicleState.FAILSAFE,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.DEGRADED: {
        VehicleState.RUNNING,
        VehicleState.FAILSAFE,
        VehicleState.RETURNING_HOME,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.RECOVERY_REQUESTED: {
        VehicleState.RETURNING_HOME,
        VehicleState.ABORTED,
    },
    VehicleState.FAILSAFE: {
        VehicleState.SAFE_HOLD,
        VehicleState.RETURNING_HOME,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.RETURNING_HOME: {
        VehicleState.SAFE_HOLD,
        VehicleState.COMPLETED,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.SAFE_HOLD: {
        VehicleState.RECOVERED,
        VehicleState.ABORTED,
        VehicleState.SHUTDOWN,
    },
    VehicleState.RECOVERED: {
        VehicleState.RUNNING,
        VehicleState.ABORTED,
    },
    VehicleState.COMPLETED: {VehicleState.SHUTDOWN},
    VehicleState.ABORTED: {VehicleState.SHUTDOWN},
    VehicleState.SHUTDOWN: set(),
}


class FailsafeManager:
    def __init__(
        self,
        on_transition: Callable[[VehicleState, VehicleState], None] | None = None,
    ):
        self._state = VehicleState.INIT
        self._on_transition = on_transition

    @property
    def state(self) -> VehicleState:
        return self._state

    def transition(
        self,
        new_state: VehicleState,
        reason: str = "",
        severity: FaultSeverity = FaultSeverity.INFO,
    ) -> None:
        allowed = _ALLOWED_TRANSITIONS[self._state]
        if new_state not in allowed:
            raise ValueError(
                f"Illegal transition {self._state.value} -> {new_state.value} (reason: {reason})"
            )
        old_state = self._state
        self._state = new_state
        if self._on_transition:
            self._on_transition(old_state, new_state)

    def enter_failsafe(
        self, subsystem: str, message: str, fault_code: str = "TIMEOUT"
    ) -> None:
        """Convenience helper: move from RUNNING/DEGRADED/PAUSED into FAILSAFE."""
        if self._state in (
            VehicleState.RUNNING,
            VehicleState.DEGRADED,
            VehicleState.PAUSED,
        ):
            self.transition(
                VehicleState.FAILSAFE, reason=message, severity=FaultSeverity.CRITICAL
            )

    def reset(self) -> None:
        """Reset to INIT (used to restart from safe hold)."""
        self._state = VehicleState.INIT
