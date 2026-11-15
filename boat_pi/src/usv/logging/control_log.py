"""Per-cycle navigation telemetry CSV for post-mission controller tuning.

Every control-loop iteration of ``MissionExecutor`` produces one row with the
full command chain inputs/outputs (position, heading, heading error,
cross-track error, target bearing, forward/turn commands, left/right thrust)
plus the environment state (battery, vehicle state).

This is how the operator actually tunes the controller on the water: instead
of watching the boat, they plot heading_error / turn_command / left_right
as columns and see overshoot, undershoot, and oscillation directly.

Rows are written to ``output/csv/<mission_id>/control.csv``.
"""

from __future__ import annotations

import csv
import threading
import weakref
from pathlib import Path
from typing import Any

_CONTROL_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "elapsed_s",
    "lat",
    "lon",
    "heading_deg",
    "target_heading_deg",
    "heading_error_deg",
    "cross_track_error_m",
    "distance_to_wp_m",
    "forward_pct",
    "turn_pct",
    "left_thrust_pct",
    "right_thrust_pct",
    "wp_index",
    "leg_type",
    "battery_voltage",
    "vessel_state",
)


class ControlLoopLogger:
    """Appends one row per navigation control iteration (thread-safe)."""

    #: Weak registry so tests / emergency shutdown can release every CSV handle.
    _instances: weakref.WeakSet[ControlLoopLogger] = weakref.WeakSet()
    _registry_lock = threading.Lock()

    def __init__(self, mission_id: str, output_dir: str | Path):
        self.mission_id = mission_id
        self.directory = Path(output_dir) / "csv" / mission_id
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "control.csv"
        self._lock = threading.Lock()
        self._file = self.path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=list(_CONTROL_COLUMNS))
        self._writer.writeheader()
        self._rows = 0
        self._closed = False
        with ControlLoopLogger._registry_lock:
            ControlLoopLogger._instances.add(self)

    def write_row(
        self,
        *,
        elapsed_s: float,
        lat: float,
        lon: float,
        heading_deg: float,
        target_heading_deg: float | None,
        heading_error_deg: float,
        cross_track_error_m: float,
        distance_to_wp_m: float | None,
        forward_pct: float,
        turn_pct: float,
        left_thrust_pct: float,
        right_thrust_pct: float,
        wp_index: int,
        leg_type: str,
        battery_voltage: float | None,
        vessel_state: str,
        timestamp: str,
    ) -> None:
        """Append a control-loop row. Safe to call from any thread."""
        with self._lock:
            if self._closed:
                return
            row: dict[str, Any] = {
                "timestamp": timestamp,
                "elapsed_s": f"{elapsed_s:.3f}",
                "lat": f"{lat:.8f}",
                "lon": f"{lon:.8f}",
                "heading_deg": f"{heading_deg:.2f}",
                "target_heading_deg": (
                    f"{target_heading_deg:.2f}"
                    if target_heading_deg is not None
                    else ""
                ),
                "heading_error_deg": f"{heading_error_deg:.2f}",
                "cross_track_error_m": f"{cross_track_error_m:.3f}",
                "distance_to_wp_m": (
                    f"{distance_to_wp_m:.2f}" if distance_to_wp_m is not None else ""
                ),
                "forward_pct": f"{forward_pct:.1f}",
                "turn_pct": f"{turn_pct:.1f}",
                "left_thrust_pct": f"{left_thrust_pct:.1f}",
                "right_thrust_pct": f"{right_thrust_pct:.1f}",
                "wp_index": wp_index,
                "leg_type": leg_type,
                "battery_voltage": (
                    f"{battery_voltage:.2f}" if battery_voltage is not None else ""
                ),
                "vessel_state": vessel_state,
            }
            self._writer.writerow(row)
            self._rows += 1
            if self._rows % 32 == 0:
                self._file.flush()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._file.flush()
            self._file.close()
        with ControlLoopLogger._registry_lock:
            ControlLoopLogger._instances.discard(self)

    @classmethod
    def close_all(cls) -> None:
        """Close every live control-loop CSV (test / emergency shutdown)."""
        with cls._registry_lock:
            instances = list(cls._instances)
        for instance in instances:
            instance.close()
