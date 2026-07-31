"""Hardware Abstraction Layer (HAL) interfaces.

Every real or simulated device implements these Protocols. Higher layers
(control, mission) depend only on these interfaces, never on concrete
drivers (pyserial, RPi.GPIO, smbus, etc.) — this is what makes the stack
unit-testable without hardware and portable across board revisions.
"""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

from usv.models import GNSSRecord, DepthRecord


@runtime_checkable
class GNSSInterface(Protocol):
    def read(self) -> Optional[GNSSRecord]:
        """Return the latest GNSS fix, or None if no fresh data is available."""
        ...

    def is_healthy(self) -> bool:
        ...


@runtime_checkable
class ThrusterInterface(Protocol):
    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        """Command left/right thrust in percent, range [-100, 100]."""
        ...

    def stop(self) -> None:
        """Immediately command zero thrust on both channels."""
        ...

    def is_healthy(self) -> bool:
        ...


@runtime_checkable
class EchoSounderInterface(Protocol):
    def read(self) -> Optional[DepthRecord]:
        ...

    def is_healthy(self) -> bool:
        ...


@runtime_checkable
class BatteryMonitorInterface(Protocol):
    def read_voltage(self) -> float:
        ...

    def read_current(self) -> float:
        ...

    def read_percent(self) -> float:
        ...

    def is_healthy(self) -> bool:
        ...


@runtime_checkable
class EStopInterface(Protocol):
    def is_triggered(self) -> bool:
        ...
