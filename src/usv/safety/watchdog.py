"""Watchdog: monitors heartbeat ages from each subsystem and reports faults.

Pure logic, time source injected via a `now_fn` callable — this keeps
watchdog behavior deterministically testable (fake clock in unit tests)
per the design spec's "deterministic execution where applicable" requirement.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class WatchdogFault:
    subsystem: str
    age_s: float
    timeout_s: float


class Watchdog:
    def __init__(
        self, timeouts_s: dict[str, float], now_fn: Callable[[], float] | None = None
    ):
        self._timeouts = dict(timeouts_s)
        self._last_seen: dict[str, float] = {}
        self._now = now_fn or time.monotonic

    def heartbeat(self, subsystem: str) -> None:
        if subsystem not in self._timeouts:
            raise KeyError(f"Unknown subsystem for watchdog: {subsystem}")
        self._last_seen[subsystem] = self._now()

    def check(self) -> list[WatchdogFault]:
        """Return a list of faults for subsystems that have exceeded their
        timeout (or never sent a heartbeat at all)."""
        faults: list[WatchdogFault] = []
        now = self._now()
        for subsystem, timeout in self._timeouts.items():
            last = self._last_seen.get(subsystem)
            age = now - last if last is not None else float("inf")
            if age > timeout:
                faults.append(
                    WatchdogFault(subsystem=subsystem, age_s=age, timeout_s=timeout)
                )
        return faults
