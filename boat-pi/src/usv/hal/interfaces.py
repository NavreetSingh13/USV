"""Hardware Abstraction Layer interfaces.

All real and simulated drivers implement these protocols so the application
layer can be written against pure interfaces. Every interface has an
``is_healthy()`` method that the startup self-test and the executor's
failsafe watchdog both use.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from usv.models import GNSSRecord


class GNSSInterface(ABC):
    """Interface for GNSS/DGPS receivers."""

    @abstractmethod
    def read(self) -> GNSSRecord | None:
        """Return the latest fix, or None if no data available."""

    @abstractmethod
    def is_healthy(self) -> bool:
        """True if the receiver is streaming valid data."""

    def has_stream(self) -> bool:
        """True if the port is streaming NMEA (even without a qualified fix)."""
        return False


@dataclass
class BatteryReading:
    """Battery monitor reading."""

    voltage_v: float
    current_a: float
    power_w: float
    percent: float


class BatteryMonitorInterface(ABC):
    """Interface for battery monitors."""

    @abstractmethod
    def read_voltage(self) -> float:
        """Return bus voltage in volts."""

    @abstractmethod
    def read_current(self) -> float:
        """Return current in amperes (positive = discharge)."""

    @abstractmethod
    def read_power(self) -> float:
        """Return power in watts."""

    @abstractmethod
    def read_percent(self) -> float | None:
        """Return state of charge as percentage (0-100), or None if unknown."""

    @abstractmethod
    def is_healthy(self) -> bool:
        """True if the monitor is communicating."""


class CompassInterface(ABC):
    """Interface for heading sensors."""

    @abstractmethod
    def read_heading_deg(self) -> float | None:
        """Return heading in degrees (0-360), or None if unavailable."""

    @abstractmethod
    def is_healthy(self) -> bool:
        """True if the compass is returning valid headings."""


class ThrusterInterface(ABC):
    """Interface for thrusters/ESCs."""

    @abstractmethod
    def enable(self) -> None:
        """Enable the thrusters (arm)."""

    @abstractmethod
    def disable(self) -> None:
        """Disable the thrusters (disarm)."""

    @abstractmethod
    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        """Set thrust for left and right channels (-100 to 100)."""

    @abstractmethod
    def stop(self) -> None:
        """Immediately stop both thrusters (neutral)."""

    @abstractmethod
    def is_healthy(self) -> bool:
        """True if thrusters are enabled and responding."""


class CameraInterface(ABC):
    """Interface for cameras."""

    @abstractmethod
    def start(self) -> None:
        """Start the camera stream."""

    @abstractmethod
    def stop(self) -> None:
        """Stop the camera stream."""

    @abstractmethod
    def capture_frame(self) -> bytes | None:
        """Return the latest JPEG frame, or None if not ready."""

    @abstractmethod
    def is_healthy(self) -> bool:
        """True if the camera is streaming frames."""


class DGPSInterface(GNSSInterface):
    """Extended interface for DGPS receivers with correction data."""

    @abstractmethod
    def get_correction_age(self) -> float | None:
        """Age of DGPS corrections in seconds, or None if unavailable."""

    @abstractmethod
    def get_station_id(self) -> int | None:
        """DGPS reference station ID, or None."""

    @abstractmethod
    def is_dgps_active(self) -> bool:
        """True if DGPS corrections are being applied."""


class WiFiHaLowInterface(ABC):
    """Interface for WiFi HaLow (802.11ah) radio modules.

    Used for long-range, low-power communication in remote areas.
    """

    @abstractmethod
    def connect(self, ssid: str, password: str) -> bool:
        """Connect to a HaLow network."""

    @abstractmethod
    def disconnect(self) -> None:
        """Disconnect from the network."""

    @abstractmethod
    def is_connected(self) -> bool:
        """True if associated with an AP."""

    @abstractmethod
    def get_signal_strength(self) -> int | None:
        """RSSI in dBm, or None if unavailable."""

    @abstractmethod
    def get_channel(self) -> int | None:
        """Current operating channel."""

    @abstractmethod
    def get_data_rate(self) -> float | None:
        """Current data rate in Mbps."""

    @abstractmethod
    def is_healthy(self) -> bool:
        """True if the radio is operational."""