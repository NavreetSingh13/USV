"""Core data model: dataclasses shared across all subsystems.

All models are plain, serializable dataclasses (JSON/YAML/SQLite friendly)
with no business logic and no hardware dependencies.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class VehicleState(str, Enum):
    INIT = "INIT"
    SELF_TEST = "SELF_TEST"
    READY = "READY"
    MISSION_LOADED = "MISSION_LOADED"
    MISSION_VALIDATED = "MISSION_VALIDATED"
    HOME_ACQUIRING = "HOME_ACQUIRING"
    ARMED = "ARMED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    DEGRADED = "DEGRADED"
    RECOVERY_REQUESTED = "RECOVERY_REQUESTED"
    RETURNING_HOME = "RETURNING_HOME"
    SAFE_HOLD = "SAFE_HOLD"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"
    FAILSAFE = "FAILSAFE"
    RECOVERED = "RECOVERED"
    SHUTDOWN = "SHUTDOWN"


class FaultSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class FixQuality(int, Enum):
    NO_FIX = 0
    GPS = 1
    DGPS = 2
    PPS = 3
    RTK_FIXED = 4
    RTK_FLOAT = 5
    ESTIMATED = 6
    MANUAL = 7
    SIMULATED = 8

    @classmethod
    def from_nmea(cls, val: int) -> FixQuality:
        try:
            return cls(val)
        except ValueError:
            return cls.NO_FIX


@dataclass
class HomePosition:
    latitude: float
    longitude: float
    altitude_m: float = 0.0
    acquired_at: str = field(default_factory=_utcnow)
    num_samples: int = 0
    std_dev_m: float = 0.0
    fix_quality: int = 0
    num_satellites: int = 0
    hdop: float = 0.0
    valid: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Waypoint:
    lat: float
    lon: float
    index: int
    leg_type: str = "survey"  # "survey" | "transit" | "turn" | "home"
    altitude_m: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SurveyArea:
    polygon: list[list[float]]  # list of [lat, lon]
    crs: str = "EPSG:4326"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Mission:
    id: str
    name: str
    survey_area: SurveyArea
    waypoints: list[Waypoint] = field(default_factory=list)
    planned_speed_mps: float = 1.5
    line_spacing_m: float = 5.0
    created_at: str = field(default_factory=_utcnow)
    home_position: HomePosition | None = None
    survey_orientation_deg: float = 0.0
    boundary_margin_m: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GNSSRecord:
    timestamp: str
    lat: float
    lon: float
    alt_m: float
    fix_quality: int  # 0=no fix,1=GPS,2=DGPS,4=RTK fixed,5=RTK float
    hdop: float
    num_sats: int
    speed_mps: float = 0.0
    course_deg: float = 0.0
    vdop: float = 0.0
    heading_deg: float | None = None
    horizontal_accuracy_m: float | None = None
    age_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DepthRecord:
    timestamp: str
    depth_m: float
    lat: float
    lon: float
    quality: str = "good"  # "good" | "questionable" | "bad"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TelemetryPacket:
    timestamp: str
    lat: float
    lon: float
    heading_deg: float
    speed_mps: float
    battery_pct: float
    state: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HealthStatus:
    timestamp: str
    subsystem: str
    status: str  # "OK" | "DEGRADED" | "FAULT"
    fault_code: str | None = None
    message: str | None = None
    severity: FaultSeverity = FaultSeverity.INFO

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass
class SurveyStatistics:
    """Measured survey statistics reported at the end of a mission.

    Distance/area values:
      - ``planned_*`` values are computed purely from the planned mission
        geometry (the boundary polygon and the generated waypoint path).
      - ``actual_*`` values are accumulated from the raw GNSS fix stream as
        the vehicle actually travelled. Raw GNSS fixes carry positioning
        noise, so ``actual_track_length_m`` will generally exceed
        ``planned_track_length_m``; they are intentionally reported as
        separate metrics so the discrepancy is explicit and honest.
      - ``covered_area_m2`` is the shoelace area enclosed by the actual
        traversed track (a software-computed proxy). A true swath-based
        coverage figure additionally requires a physically measured swath
        width, which is not assumed here (see HARDWARE_ASSUMPTIONS.md).
    """

    planned_area_m2: float
    covered_area_m2: float
    planned_track_length_m: float
    actual_track_length_m: float
    num_depth_samples: int
    avg_depth_m: float | None = None
    num_waypoints_total: int = 0
    num_waypoints_reached: int = 0
    survey_completion_pct: float = 0.0
    mission_duration_s: float = 0.0

    @property
    def coverage_pct(self) -> float:
        if self.planned_area_m2 <= 0:
            return 0.0
        return min(100.0, 100.0 * self.covered_area_m2 / self.planned_area_m2)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["coverage_pct"] = self.coverage_pct
        return d


@dataclass
class MissionReport:
    """Full end-of-mission report persisted to JSON and SQLite.

    ``statistics`` carries the numeric survey results; the other fields are
    mission/run metadata (software version, config schema version, and the
    start/end/home positions at the given fix quality).
    """

    mission_id: str
    start_time: str
    end_time: str
    statistics: SurveyStatistics
    faults: list[HealthStatus] = field(default_factory=list)
    final_state: str = VehicleState.COMPLETED.value
    software_version: str = ""
    config_schema_version: int = 0
    start_position: dict[str, Any] | None = None
    end_position: dict[str, Any] | None = None
    home_position: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "statistics": self.statistics.to_dict(),
            "faults": [f.to_dict() for f in self.faults],
            "final_state": self.final_state,
            "software_version": self.software_version,
            "config_schema_version": self.config_schema_version,
            "start_position": self.start_position,
            "end_position": self.end_position,
            "home_position": self.home_position,
        }
