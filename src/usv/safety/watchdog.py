"""Watchdog: monitors heartbeat ages from each subsystem and reports faults.

Pure logic, time source injected via a `now_fn` callable — this keeps
watchdog behavior deterministically testable (fake clock in unit tests)
per the design spec's "deterministic execution where applicable" requirement.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


@dataclass
class WatchdogFault:
    subsystem: str
    age_s: float
    timeout_s: float


class Watchdog:
    def __init__(self, timeouts_s: Dict[str, float], now_fn: Optional[Callable[[], float]] = None):
        self._timeouts = dict(timeouts_s)
        self._last_seen: Dict[str, float] = {}
        self._now = now_fn or time.monotonic

    def heartbeat(self, subsystem: str) -> None:
        if subsystem not in self._timeouts:
            raise KeyError(f"Unknown subsystem for watchdog: {subsystem}")
        self._last_seen[subsystem] = self._now()

    def check(self) -> List[WatchdogFault]:
        """Return a list of faults for subsystems that have exceeded their
        timeout (or never sent a heartbeat at all)."""
        faults: List[WatchdogFault] = []
        now = self._now()
        for subsystem, timeout in self._timeouts.items():
            last = self._last_seen.get(subsystem)
            age = now - last if last is not None else float("inf")
            if age > timeout:
                faults.append(WatchdogFault(subsystem=subsystem, age_s=age, timeout_s=timeout))
        return faults
