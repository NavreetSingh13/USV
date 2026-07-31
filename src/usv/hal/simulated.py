"""Software-in-the-loop simulated hardware implementations.

Used for unit/integration testing, CI, and desktop development without
physical hardware attached. Implements the same Protocols as the real
drivers so `MissionExecutor` cannot tell the difference.
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from usv.models import GNSSRecord, DepthRecord


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SimulatedHardware:
    """Bundles all simulated devices and a simple kinematic vehicle model.

    A single object drives GNSS/echo-sounder readback so tests can move
    the vehicle and immediately see consistent sensor data.
    """

    lat: float = 37.8199
    lon: float = -122.4783
    heading_deg: float = 0.0
    speed_mps: float = 0.0
    battery_voltage: float = 24.0
    inject_gnss_fault: bool = False
    inject_echo_fault: bool = False
    inject_estop: bool = False
    _last_update: float = 0.0

    # --- internal kinematics -------------------------------------------------
    def step(self, left_pct: float, right_pct: float, dt: float) -> None:
        avg = (left_pct + right_pct) / 2.0
        diff = (right_pct - left_pct) / 2.0
        self.speed_mps = max(0.0, avg / 100.0 * 2.0)  # up to 2 m/s at 100%
        turn_rate_dps = diff * 3.0  # deg/s per % differential
        self.heading_deg = (self.heading_deg + turn_rate_dps * dt) % 360.0

        d_m = self.speed_mps * dt
        d_lat = (d_m * math.cos(math.radians(self.heading_deg))) / 111_320.0
        d_lon = (
            d_m
            * math.sin(math.radians(self.heading_deg))
            / (111_320.0 * math.cos(math.radians(self.lat)) + 1e-9)
        )
        self.lat += d_lat
        self.lon += d_lon
        self.battery_voltage = max(18.0, self.battery_voltage - 0.00002 * dt)
        self._last_update = time.monotonic()

    # --- GNSSInterface ---------------------------------------------------
    def gnss_read(self) -> Optional[GNSSRecord]:
        if self.inject_gnss_fault:
            return None
        return GNSSRecord(
            timestamp=_now_iso(),
            lat=self.lat,
            lon=self.lon,
            alt_m=0.0,
            fix_quality=1,
            hdop=1.0 + random.random() * 0.3,
            num_sats=10,
        )

    def gnss_healthy(self) -> bool:
        return not self.inject_gnss_fault

    # --- EchoSounderInterface --------------------------------------------
    def echo_read(self) -> Optional[DepthRecord]:
        if self.inject_echo_fault:
            return None
        depth = 5.0 + 2.0 * math.sin(math.radians(self.lat * 1000))
        return DepthRecord(
            timestamp=_now_iso(), depth_m=round(depth, 2), lat=self.lat, lon=self.lon
        )

    def echo_healthy(self) -> bool:
        return not self.inject_echo_fault

    # --- BatteryMonitorInterface ------------------------------------------
    def battery_voltage_read(self) -> float:
        return self.battery_voltage

    def battery_percent_read(self) -> float:
        return max(0.0, min(100.0, (self.battery_voltage - 18.0) / (25.2 - 18.0) * 100.0))

    # --- EStopInterface -----------------------------------------------------
    def estop_triggered(self) -> bool:
        return self.inject_estop


class SimGNSS:
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw

    def read(self) -> Optional[GNSSRecord]:
        return self._hw.gnss_read()

    def is_healthy(self) -> bool:
        return self._hw.gnss_healthy()


class SimThrusters:
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw
        self._last_left = 0.0
        self._last_right = 0.0
        self._healthy = True

    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        self._last_left = max(-100.0, min(100.0, left_pct))
        self._last_right = max(-100.0, min(100.0, right_pct))

    def stop(self) -> None:
        self._last_left = 0.0
        self._last_right = 0.0

    def is_healthy(self) -> bool:
        return self._healthy

    @property
    def last_left(self) -> float:
        return self._last_left

    @property
    def last_right(self) -> float:
        return self._last_right


class SimEchoSounder:
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw

    def read(self) -> Optional[DepthRecord]:
        return self._hw.echo_read()

    def is_healthy(self) -> bool:
        return self._hw.echo_healthy()


class SimBattery:
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw

    def read_voltage(self) -> float:
        return self._hw.battery_voltage_read()

    def read_current(self) -> float:
        return 2.5

    def read_percent(self) -> float:
        return self._hw.battery_percent_read()

    def is_healthy(self) -> bool:
        return True


class SimEStop:
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw

    def is_triggered(self) -> bool:
        return self._hw.estop_triggered()
