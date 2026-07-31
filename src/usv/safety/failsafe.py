"""Failsafe state machine.

Implements the conceptual failsafe strategy from the design spec:
INIT -> READY -> RUNNING -> {DEGRADED, FAILSAFE} -> SAFE_HOLD -> RECOVERED|ABORTED

This module owns *state transitions only*; it does not directly drive
hardware. The mission executor observes the FailsafeManager's state and
reacts (e.g., zeroing thrust) — keeping safety logic decoupled from control.
"""
from __future__ import annotations

from typing import Callable, List, Optional

from usv.models import HealthStatus, VehicleState, FaultSeverity


_ALLOWED_TRANSITIONS = {
    VehicleState.INIT: {VehicleState.READY, VehicleState.ABORTED},
    VehicleState.READY: {VehicleState.RUNNING, VehicleState.ABORTED},
    VehicleState.RUNNING: {
        VehicleState.DEGRADED,
        VehicleState.FAILSAFE,
        VehicleState.COMPLETE,
        VehicleState.ABORTED,
    },
    VehicleState.DEGRADED: {
        VehicleState.RUNNING,
        VehicleState.FAILSAFE,
        VehicleState.ABORTED,
    },
    VehicleState.FAILSAFE: {VehicleState.SAFE_HOLD, VehicleState.ABORTED},
    VehicleState.SAFE_HOLD: {VehicleState.RECOVERED, VehicleState.ABORTED},
    VehicleState.RECOVERED: {VehicleState.RUNNING, VehicleState.ABORTED},
    VehicleState.COMPLETE: set(),
    VehicleState.ABORTED: set(),
}


class FailsafeManager:
    def __init__(self, on_transition: Optional[Callable[[VehicleState, VehicleState], None]] = None):
        self._state = VehicleState.INIT
        self._on_transition = on_transition
        self._history: List[HealthStatus] = []

    @property
    def state(self) -> VehicleState:
        return self._state

    def transition(self, new_state: VehicleState, reason: str = "", severity: FaultSeverity = FaultSeverity.INFO) -> None:
        if new_state not in _ALLOWED_TRANSITIONS[self._state]:
            raise ValueError(f"Illegal transition {self._state} -> {new_state}")
        old_state = self._state
        self._state = new_state
        if self._on_transition:
            self._on_transition(old_state, new_state)

    def enter_failsafe(self, subsystem: str, message: str, fault_code: str = "TIMEOUT") -> None:
        """Convenience helper: move from RUNNING/DEGRADED into FAILSAFE."""
        if self._state in (VehicleState.RUNNING, VehicleState.DEGRADED):
            self.transition(VehicleState.FAILSAFE, reason=message, severity=FaultSeverity.CRITICAL)
        # SAFE_HOLD is entered by the executor once thrust is confirmed zeroed
        # and mission state has been flushed to disk (see MissionExecutor).
