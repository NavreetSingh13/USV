"""Minimal state estimator: fuses the latest GNSS fix (and optionally a
compass/IMU heading, not required for v0.1) into a single VehiclePose.

Kept intentionally simple for v0.1 — a natural extension point for an
EKF/complementary filter is noted in the design spec's extensibility section.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from usv.models import GNSSRecord


@dataclass
class VehiclePose:
    lat: float
    lon: float
    heading_deg: float
    speed_mps: float
    timestamp: str


class StateEstimator:
    def __init__(self):
        self._prev_fix: Optional[GNSSRecord] = None
        self._heading_deg: float = 0.0
        self._speed_mps: float = 0.0

    def update(self, fix: GNSSRecord) -> VehiclePose:
        if self._prev_fix is not None:
            d_lat = fix.lat - self._prev_fix.lat
            d_lon = fix.lon - self._prev_fix.lon
            if abs(d_lat) > 1e-9 or abs(d_lon) > 1e-9:
                # Course-over-ground from consecutive fixes (course made good).
                self._heading_deg = (
                    math.degrees(math.atan2(d_lon, d_lat)) % 360.0
                )
                dist_m = math.hypot(d_lat * 111_320.0,
                                     d_lon * 111_320.0 * math.cos(math.radians(fix.lat)))
                self._speed_mps = dist_m  # approximation; assumes ~1s update cadence

        self._prev_fix = fix
        return VehiclePose(
            lat=fix.lat,
            lon=fix.lon,
            heading_deg=self._heading_deg,
            speed_mps=self._speed_mps,
            timestamp=fix.timestamp,
        )
