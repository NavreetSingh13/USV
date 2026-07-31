"""Core data model: dataclasses shared across all subsystems.

All models are plain, serializable dataclasses (JSON/YAML/SQLite friendly)
with no business logic and no hardware dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Dict, Any


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class VehicleState(str, Enum):
    INIT = "INIT"
    READY = "READY"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    FAILSAFE = "FAILSAFE"
    SAFE_HOLD = "SAFE_HOLD"
    RECOVERED = "RECOVERED"
    ABORTED = "ABORTED"
    COMPLETE = "COMPLETE"


class FaultSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass
class Waypoint:
    lat: float
    lon: float
    index: int
    leg_type: str = "survey"  # "survey" | "transit" | "turn"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SurveyArea:
    polygon: List[List[float]]  # list of [lat, lon]
    crs: str = "EPSG:4326"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Mission:
    id: str
    name: str
    survey_area: SurveyArea
    waypoints: List[Waypoint] = field(default_factory=list)
    planned_speed_mps: float = 1.5
    line_spacing_m: float = 5.0
    created_at: str = field(default_factory=_utcnow)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d


@dataclass
class GNSSRecord:
    timestamp: str
    lat: float
    lon: float
    alt_m: float
    fix_quality: int  # 0=no fix,1=GPS,2=DGPS,4=RTK fixed,5=RTK float
    hdop: float
    num_sats: int

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DepthRecord:
    timestamp: str
    depth_m: float
    lat: float
    lon: float
    quality: str = "good"  # "good" | "questionable" | "bad"

    def to_dict(self) -> Dict[str, Any]:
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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class HealthStatus:
    timestamp: str
    subsystem: str
    status: str  # "OK" | "DEGRADED" | "FAULT"
    fault_code: Optional[str] = None
    message: Optional[str] = None
    severity: FaultSeverity = FaultSeverity.INFO

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass
class SurveyStatistics:
    planned_area_m2: float
    covered_area_m2: float
    planned_track_length_m: float
    actual_track_length_m: float
    num_depth_samples: int
    avg_depth_m: Optional[float] = None

    @property
    def coverage_pct(self) -> float:
        if self.planned_area_m2 <= 0:
            return 0.0
        return min(100.0, 100.0 * self.covered_area_m2 / self.planned_area_m2)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["coverage_pct"] = self.coverage_pct
        return d


@dataclass
class MissionReport:
    mission_id: str
    start_time: str
    end_time: str
    statistics: SurveyStatistics
    faults: List[HealthStatus] = field(default_factory=list)
    final_state: str = VehicleState.COMPLETE.value

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "statistics": self.statistics.to_dict(),
            "faults": [f.to_dict() for f in self.faults],
            "final_state": self.final_state,
        }
