"""Hardware Abstraction Layer (HAL) interfaces.

Every real or simulated device implements these Protocols. Higher layers
(control, mission) depend only on these interfaces, never on concrete
drivers (pyserial, RPi.GPIO, smbus, etc.) — this is what makes the stack
unit-testable without hardware and portable across board revisions.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from usv.models import DepthRecord, GNSSRecord


@runtime_checkable
class GNSSInterface(Protocol):
    def read(self) -> GNSSRecord | None:
        """Return the latest GNSS fix, or None if no fresh data is available."""
        ...

    def is_healthy(self) -> bool: ...


@runtime_checkable
class CompassInterface(Protocol):
    def read_heading_deg(self) -> float | None:
        """Return the true vehicle heading in degrees [0, 360), or None."""
        ...

    def is_healthy(self) -> bool: ...


@runtime_checkable
class ThrusterInterface(Protocol):
    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        """Command left/right thrust in percent, range [-100, 100]."""
        ...

    def stop(self) -> None:
        """Immediately command zero thrust on both channels."""
        ...

    def is_healthy(self) -> bool: ...

    def enable(self) -> None:
        """Explicitly enable propulsion. Must be called before set_thrust."""
        ...

    def disable(self) -> None:
        """Disable propulsion. After this, set_thrust is ignored."""
        ...


@runtime_checkable
class EchoSounderInterface(Protocol):
    def read(self) -> DepthRecord | None: ...

    def is_healthy(self) -> bool: ...


@runtime_checkable
class BatteryMonitorInterface(Protocol):
    def read_voltage(self) -> float: ...

    def read_current(self) -> float: ...

    def read_power(self) -> float: ...

    def read_percent(self) -> float | None:
        """Return state of charge in percent, or None if unavailable."""
        ...

    def read_temperature(self) -> float | None:
        """Return temperature in Celsius, or None if unavailable."""
        ...

    def is_healthy(self) -> bool: ...

    def timestamp(self) -> str:
        """Return the ISO timestamp of the last battery reading."""
        ...


@runtime_checkable
class CameraInterface(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...

    def capture_frame(self) -> bytes | None:
        """Return a raw frame (JPEG) or None if no frame available."""
        ...

    def is_healthy(self) -> bool: ...


@runtime_checkable
class EStopInterface(Protocol):
    def is_triggered(self) -> bool: ...
