"""Thread-safe event log for the operator console.

The link threads (RX, ping, command retry, file transfer) all raise events.
The UI must never be touched from those threads, so everything lands here
first: a bounded ring buffer plus a list of subscriber callbacks that the
UI drains on its own tick.

Bounded on purpose. A boat in a bad state can raise an event every control
period; an unbounded log on a Pi with an SD card is a way to run out of
space mid-survey and lose the data you actually needed.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
    OK = "OK"
    FAIL = "FAIL"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


#: Severity ordering, least to most serious.
#:
#: WARNING must rank below FAIL. It used to rank above it, which quietly broke
#: every comparison in this module: a warning was then "at least as bad as a
#: failure", so ``last_error`` was set by a warning, and the console's worst
#: severity badge stopped moving when something actually failed.
_SEVERITY_RANK: dict[Severity, int] = {
    Severity.OK: 0,
    Severity.INFO: 1,
    Severity.WARNING: 2,
    Severity.FAIL: 3,
    Severity.CRITICAL: 4,
}


@dataclass(frozen=True)
class LogEvent:
    """One line in the operator's event log."""

    severity: Severity
    source: str
    message: str
    mono_time: float = field(default_factory=time.monotonic)
    wall_time: float = field(default_factory=time.time)

    @property
    def clock(self) -> str:
        return time.strftime("%H:%M:%S", time.localtime(self.wall_time))

    def format(self) -> str:
        return (
            f"{self.clock} [{self.severity.value:<8}] {self.source:<10} {self.message}"
        )


#: ``(event) -> None``
Subscriber = Callable[[LogEvent], None]


class EventLog:
    """Bounded, thread-safe event buffer with fan-out to subscribers."""

    def __init__(self, capacity: int = 800):
        if capacity < 16:
            raise ValueError("event log capacity must be >= 16")
        self._events: deque[LogEvent] = deque(maxlen=capacity)
        self._subscribers: list[Subscriber] = []
        self._lock = threading.Lock()
        self._count = 0
        self._suppressed = 0
        self._last: LogEvent | None = None
        self._worst: Severity = Severity.INFO
        self._last_error: str | None = None

    # -- writing ------------------------------------------------------------- #
    def emit(
        self,
        severity: Severity | str,
        source: str,
        message: str,
    ) -> LogEvent:
        """Record an event and fan it out. Never raises."""
        try:
            sev = Severity(severity)
        except ValueError:
            sev = Severity.INFO
        event = LogEvent(severity=sev, source=str(source)[:24], message=str(message))
        with self._lock:
            self._events.append(event)
            self._count += 1
            self._last = event
            # The worst severity *seen this session*, not the latest one.
            # Reading the last event instead would let a routine "retry loop
            # exited" line immediately after a CRITICAL make a console that
            # missed an emergency stop report itself healthy.
            if sev.rank > self._worst.rank:
                self._worst = sev
            if sev.rank >= Severity.FAIL.rank:
                self._last_error = message
            elif sev is Severity.OK:
                self._last_error = None
            subscribers = list(self._subscribers)
        for sub in subscribers:
            try:
                sub(event)
            except Exception:  # noqa: BLE001 — a bad subscriber cannot stop logging
                # Counted, not reported: a subscriber that raises on every
                # event (a destroyed tkinter widget, say) must not turn into
                # one new log line per event for the rest of the session.
                with self._lock:
                    self._suppressed += 1
        return event

    def info(self, source: str, message: str) -> LogEvent:
        return self.emit(Severity.INFO, source, message)

    def ok(self, source: str, message: str) -> LogEvent:
        return self.emit(Severity.OK, source, message)

    def warn(self, source: str, message: str) -> LogEvent:
        return self.emit(Severity.WARNING, source, message)

    def fail(self, source: str, message: str) -> LogEvent:
        return self.emit(Severity.FAIL, source, message)

    def critical(self, source: str, message: str) -> LogEvent:
        return self.emit(Severity.CRITICAL, source, message)

    # -- reading ------------------------------------------------------------- #
    def subscribe(self, callback: Subscriber) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def recent(self, limit: int = 100) -> list[LogEvent]:
        with self._lock:
            events = list(self._events)
        return events[-limit:] if limit > 0 else events

    def worst_since_start(self) -> Severity:
        """The most severe event since the last :meth:`clear`.

        Deliberately sticky: a session that dropped an emergency stop stays
        flagged until it is cleared, so routine chatter after the fact cannot
        quietly mark the console healthy again.
        """
        with self._lock:
            return self._worst

    @property
    def suppressed(self) -> int:
        """How many subscriber callbacks raised and were ignored."""
        with self._lock:
            return self._suppressed

    @property
    def count(self) -> int:
        """Total events emitted, including any the buffer has evicted."""
        with self._lock:
            return self._count

    @property
    def last(self) -> LogEvent | None:
        with self._lock:
            return self._last

    @property
    def last_error(self) -> str | None:
        """The most recent FAIL-or-worse message, cleared by an OK."""
        with self._lock:
            return self._last_error

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._worst = Severity.INFO


__all__ = ["EventLog", "LogEvent", "Severity", "Subscriber"]
