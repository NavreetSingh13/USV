"""Aggregates per-subsystem health into a single snapshot for telemetry
and logging. Consumes Watchdog faults and hardware `.is_healthy()` checks;
does not itself decide failsafe transitions (that is FailsafeManager's job).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List

from usv.models import HealthStatus, FaultSeverity
from usv.safety.watchdog import WatchdogFault


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class HealthMonitor:
    def __init__(self):
        self._latest: Dict[str, HealthStatus] = {}

    def record_ok(self, subsystem: str, message: str = "nominal") -> None:
        self._latest[subsystem] = HealthStatus(
            timestamp=_now_iso(), subsystem=subsystem, status="OK", message=message
        )

    def record_fault(
        self, subsystem: str, message: str, fault_code: str = "UNKNOWN",
        severity: FaultSeverity = FaultSeverity.CRITICAL,
    ) -> None:
        self._latest[subsystem] = HealthStatus(
            timestamp=_now_iso(),
            subsystem=subsystem,
            status="FAULT",
            fault_code=fault_code,
            message=message,
            severity=severity,
        )

    def apply_watchdog_faults(self, faults: List[WatchdogFault]) -> None:
        for f in faults:
            self.record_fault(
                subsystem=f.subsystem,
                message=f"heartbeat stale ({f.age_s:.1f}s > {f.timeout_s:.1f}s)",
                fault_code="HEARTBEAT_TIMEOUT",
                severity=FaultSeverity.CRITICAL,
            )

    def snapshot(self) -> List[HealthStatus]:
        return list(self._latest.values())

    def has_critical_fault(self) -> bool:
        return any(
            hs.status == "FAULT" and hs.severity == FaultSeverity.CRITICAL
            for hs in self._latest.values()
        )
