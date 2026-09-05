"""Active safety monitoring: continuously evaluates health signals and
raises faults with configured severity, debounce, hysteresis, and recovery.

This complements the FailsafeManager state machine — SafetyManager decides
WHETHER a fault condition exists; FailsafeManager decides WHAT state to
transition to. The mission/application layer reacts by commanding safe
behavior.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from usv.models import FaultSeverity, HealthStatus

MonitoringLevel = str  # "INFO" | "WARNING" | "CRITICAL"


@dataclass
class SafetyRuleResult:
    """Result of evaluating a single safety rule."""

    active: bool
    level: MonitoringLevel
    message: str
    fault_code: str


@dataclass
class _RuleState:
    """Internal debounce/hysteresis state for a rule."""

    active_condition: bool = False
    active_since: float | None = None
    currently_latched: bool = False
    cleardown_active: bool = False
    cleardown_since: float = 0.0


class SafetyManager:
    """Evaluates configured safety conditions and emits HealthStatus events.

    Each registered rule is a callable that returns a SafetyRuleResult or
    False/None when the condition is not present. Rules are debounced and,
    where applicable, use hysteresis to avoid oscillation.
    """

    def __init__(self, now_fn: Callable[[], float] | None = None):
        self._now = now_fn or time.monotonic
        self._rules: dict[
            str, tuple[Callable[[], SafetyRuleResult | None], float, float]
        ] = {}
        self._states: dict[str, _RuleState] = {}
        self._handlers: list[Callable[[HealthStatus], None]] = []
        self._current: dict[str, HealthStatus] = {}

    def register_rule(
        self,
        name: str,
        evaluator: Callable[[], SafetyRuleResult | None],
        debounce_s: float = 0.0,
        hys_clear_s: float = 0.0,
    ) -> None:
        """Register a safety rule.

        evaluator returns None/False when not firing and a
        SafetyRuleResult when firing. debounce_s is the duration a condition
        must persist before it is latched. hys_clear_s is the duration the
        condition must be absent before it clears (hysteresis).
        """
        self._rules[name] = (evaluator, debounce_s, hys_clear_s)
        self._states[name] = _RuleState()

    def subscribe(self, handler: Callable[[HealthStatus], None]) -> None:
        self._handlers.append(handler)

    def evaluate(self) -> list[HealthStatus]:
        """Evaluate all rules; return newly fired/changed HealthStatus events."""
        events: list[HealthStatus] = []
        now = self._now()

        for name, (evaluator, debounce_s, hys_clear_s) in self._rules.items():
            state = self._states[name]
            result = evaluator()
            firing = result is not None and result.active

            if firing:
                if result is None:
                    continue
                if state.active_since is None:
                    state.active_since = now
                if (
                    not state.currently_latched
                    and (now - state.active_since) >= debounce_s
                ):
                    state.currently_latched = True
                    state.cleardown_active = False
                    hs = HealthStatus(
                        timestamp=self._iso(now),
                        subsystem=name,
                        status="FAULT",
                        fault_code=result.fault_code,
                        message=result.message,
                        severity=_severity(result.level),
                    )
                    self._current[name] = hs
                    events.append(hs)
                    for h in self._handlers:
                        h(hs)
            else:
                if state.currently_latched:
                    if not state.cleardown_active:
                        state.cleardown_active = True
                        state.cleardown_since = now
                    if (now - state.cleardown_since) >= hys_clear_s:
                        state.currently_latched = False
                        state.active_since = None
                        state.cleardown_active = False
                        hs = HealthStatus(
                            timestamp=self._iso(now),
                            subsystem=name,
                            status="OK",
                            message="condition cleared",
                        )
                        self._current[name] = hs
                        events.append(hs)
                        for h in self._handlers:
                            h(hs)
        return events

    def snapshot(self) -> list[HealthStatus]:
        return list(self._current.values())

    def has_critical(self) -> bool:
        return any(
            hs.status == "FAULT" and hs.severity == FaultSeverity.CRITICAL
            for hs in self._current.values()
        )

    def has_warning_or_critical(self) -> bool:
        return any(hs.status == "FAULT" for hs in self._current.values())

    def _iso(self, monotonic_s: float) -> str:
        import datetime

        return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _severity(level: MonitoringLevel) -> FaultSeverity:
    if level == "CRITICAL":
        return FaultSeverity.CRITICAL
    if level == "WARNING":
        return FaultSeverity.WARNING
    return FaultSeverity.INFO
