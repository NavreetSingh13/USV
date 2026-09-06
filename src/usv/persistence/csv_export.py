"""CSV export: per-mission telemetry stream + end-of-mission summary.

Alongside the structured JSON report (``output/reports``) and SQLite records,
missions are also persisted as human-readable CSVs under
``output/csv/<mission_id>/``:

- ``telemetry.csv`` — one row per second of a sampled ``MissionDisplayState``
  (position, speed, heading, battery, thrust, depth, progress, ...).
- ``summary.csv`` — a single row with the mission identity, home position,
  final state, survey statistics, battery extremes and the aggregate
  telemetry metrics.

The logger is thread-safe: the mission control loop runs in one thread while
this module is fed from a sampler/GUI thread.
"""

from __future__ import annotations

import csv
import dataclasses
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from usv.models import HomePosition, Mission, MissionReport
from usv.ui import MissionDisplayState

# Leading identity/time columns, then every field of MissionDisplayState in
# dataclass order (position, speed, battery, thrust, depth, progress, ...).
_TELEMETRY_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "epoch_s",
    *tuple(f.name for f in dataclasses.fields(MissionDisplayState)),
)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TelemetryCsvLogger:
    """Writes a timestamped telemetry stream for one mission."""

    def __init__(self, mission_id: str, output_dir: str | Path):
        self.mission_id = mission_id
        self.directory = Path(output_dir) / "csv" / mission_id
        self.directory.mkdir(parents=True, exist_ok=True)
        self.telemetry_path = self.directory / "telemetry.csv"

        self._lock = threading.Lock()
        self._file = self.telemetry_path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=list(_TELEMETRY_COLUMNS))
        self._writer.writeheader()
        self._samples = 0

        # Aggregates tracked across the whole stream for the summary sheet.
        self._battery_v_min: float | None = None
        self._battery_v_max: float | None = None
        self._current_a_max: float | None = None
        self._hdop_min: float | None = None
        self._hdop_max: float | None = None
        self._max_distance_traveled_m = 0.0
        self._max_progress_pct = 0.0
        self._last_camera_healthy = True
        self._closed = False

    # -- sampling ---------------------------------------------------------- #
    def sample(self, state: MissionDisplayState) -> None:
        """Append a telemetry row. Safe to call from any thread."""
        with self._lock:
            if self._closed:
                return
            row: dict[str, object] = {
                "timestamp": _utcnow_iso(),
                "epoch_s": f"{time.time():.3f}",
            }
            for field in dataclasses.fields(MissionDisplayState):
                row[field.name] = getattr(state, field.name)
            self._writer.writerow(row)
            self._samples += 1
            if self._samples % 32 == 0:
                self._file.flush()

            v = state.battery_voltage
            if v > 0.0:
                self._battery_v_min = (
                    v if self._battery_v_min is None else min(self._battery_v_min, v)
                )
                self._battery_v_max = (
                    v if self._battery_v_max is None else max(self._battery_v_max, v)
                )
            a = state.battery_current
            if a > 0.0:
                self._current_a_max = (
                    a if self._current_a_max is None else max(self._current_a_max, a)
                )
            h = state.hdop
            if h > 0.0:
                self._hdop_min = h if self._hdop_min is None else min(self._hdop_min, h)
                self._hdop_max = h if self._hdop_max is None else max(self._hdop_max, h)
            self._max_distance_traveled_m = max(
                self._max_distance_traveled_m, state.distance_traveled_m
            )
            self._max_progress_pct = max(self._max_progress_pct, state.progress_pct)
            self._last_camera_healthy = state.camera_healthy

    def close(self) -> None:
        """Close the telemetry stream (idempotent)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._file.flush()
            self._file.close()

    # -- summary ----------------------------------------------------------- #
    def finish_summary(
        self,
        *,
        mission: Mission,
        report: MissionReport,
        home: HomePosition | None,
        boundary_kml: str = "",
        auto: bool = True,
    ) -> Path:
        """Write ``summary.csv`` and close the telemetry stream.

        Returns the summary file path. ``auto`` reflects how the run ended
        (lawnmower completion / return-home) vs. an operator or safety abort.
        """
        self.close()
        stats = report.statistics
        summary_path = self.directory / "summary.csv"

        fields = [
            ("mission_id", mission.id),
            ("mission_name", mission.name),
            ("mission_created_at_utc", mission.created_at),
            ("boundary_kml", boundary_kml),
            ("line_spacing_m", mission.line_spacing_m),
            ("planned_speed_mps", mission.planned_speed_mps),
            ("survey_orientation_deg", mission.survey_orientation_deg),
            ("home_latitude", home.latitude if home else None),
            ("home_longitude", home.longitude if home else None),
            ("home_samples", home.num_samples if home else 0),
            ("home_std_dev_m", home.std_dev_m if home else None),
            ("start_time_utc", report.start_time),
            ("end_time_utc", report.end_time),
            ("final_state", report.final_state),
            ("auto_completed", auto),
            ("start_position_lat", self._pos(report.start_position, "latitude")),
            ("start_position_lon", self._pos(report.start_position, "longitude")),
            ("end_position_lat", self._pos(report.end_position, "latitude")),
            ("end_position_lon", self._pos(report.end_position, "longitude")),
            ("waypoints_total", stats.num_waypoints_total),
            ("waypoints_reached", stats.num_waypoints_reached),
            ("completion_pct", round(stats.survey_completion_pct, 2)),
            ("planned_track_m", round(stats.planned_track_length_m, 1)),
            ("actual_track_m", round(stats.actual_track_length_m, 1)),
            ("planned_area_m2", round(stats.planned_area_m2, 1)),
            ("covered_area_m2", round(stats.covered_area_m2, 1)),
            ("coverage_pct", round(stats.coverage_pct, 2)),
            ("depth_samples", stats.num_depth_samples),
            ("avg_depth_m", round(stats.avg_depth_m, 2) if stats.avg_depth_m else None),
            ("mission_duration_s", round(stats.mission_duration_s, 1)),
            ("telemetry_samples", self._samples),
            ("battery_voltage_min_v", self._rounded(self._battery_v_min, 2)),
            ("battery_voltage_max_v", self._rounded(self._battery_v_max, 2)),
            ("current_a_max", self._rounded(self._current_a_max, 2)),
            ("hdop_min", self._rounded(self._hdop_min, 2)),
            ("hdop_max", self._rounded(self._hdop_max, 2)),
            ("max_distance_traveled_m", round(self._max_distance_traveled_m, 1)),
            ("max_progress_pct", round(self._max_progress_pct, 1)),
            ("camera_healthy", self._last_camera_healthy),
            ("software_version", report.software_version),
            ("config_schema_version", report.config_schema_version),
            (
                "faults",
                "|".join(f.message or f.fault_code or "" for f in report.faults),
            ),
        ]
        with summary_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            for key, value in fields:
                writer.writerow([key, "" if value is None else value])
        return summary_path

    # -- helpers ----------------------------------------------------------- #
    @staticmethod
    def _rounded(v: float | None, nd: int) -> float | None:
        return round(v, nd) if v is not None else None

    @staticmethod
    def _pos(d: dict | None, key: str) -> float | None:
        if not d:
            return None
        return d.get(key)


def write_waypoints_csv(mission: Mission, output_dir: str | Path) -> Path:
    """Export the planned waypoint list (lat, lon, index, leg_type).

    Written once per mission so operators have a static, readable copy of the
    generated lawnmower plan.
    """
    directory = Path(output_dir) / "csv" / mission.id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "waypoints.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["index", "latitude", "longitude", "leg_type"])
        for wp in mission.waypoints:
            writer.writerow([wp.index, wp.lat, wp.lon, wp.leg_type])
    return path
