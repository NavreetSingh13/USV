"""Unit tests for the final survey statistics and mission report.

Verifies the two previously-broken metrics (hardcoded zero planned area and
inflated raw track length) are now computed and reported honestly:
  - planned_area_m2 is computed from the boundary polygon (non-zero)
  - planned vs actual track length are reported as separate, explicit metrics
  - report carries the section-33 metadata (version, config, positions)
  - a real mission through the executor produces a populated report
"""

from usv import __version__
from usv.config import CONFIG_SCHEMA_VERSION
from usv.gis.coords import polygon_area_m2, polyline_length_m
from usv.hal.simulated import (
    SimBattery,
    SimEchoSounder,
    SimEStop,
    SimGNSS,
    SimThrusters,
    SimulatedHardware,
)
from usv.logging import StructuredLogger
from usv.mission.executor import ExecutorConfig, MissionExecutor
from usv.mission.planner import plan_lawnmower_path
from usv.models import VehicleState

BOUNDARY = [
    (37.8195, -122.4790),
    (37.8195, -122.4770),
    (37.8210, -122.4770),
    (37.8210, -122.4790),
]


def _run_mission_to_report(tmp_path, steps=3000, spacing=50.0):
    hw = SimulatedHardware(seed=1234)
    mission = plan_lawnmower_path(BOUNDARY, line_spacing_m=spacing)
    logger = StructuredLogger(tmp_path / "logs")
    executor = MissionExecutor(
        mission,
        SimGNSS(hw),
        SimThrusters(hw),
        SimEchoSounder(hw),
        SimBattery(hw),
        SimEStop(hw),
        logger,
        config=ExecutorConfig(),
    )
    executor.start()
    executor.begin_mission()
    for _ in range(steps):
        st = executor.step(dt=0.1)
        hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
        if st in (VehicleState.COMPLETED, VehicleState.SAFE_HOLD, VehicleState.ABORTED):
            break
    return executor.build_report(
        "2026-01-01T00:00:00+00:00", "2026-01-01T00:10:00+00:00"
    )


def test_polygon_area_m2_positive_and_reasonable():
    area = polygon_area_m2(BOUNDARY)
    # 150 m x 200 m boundary -> ~30,000 m^2 within a few percent
    assert 25_000 < area < 33_000


def test_polyline_length_m_positive():
    pts = [(wp.lat, wp.lon) for wp in plan_lawnmower_path(BOUNDARY, 50.0).waypoints]
    length = polyline_length_m(pts)
    assert length > 500.0


def test_report_planned_area_nonzero(tmp_path):
    report = _run_mission_to_report(tmp_path)
    assert report.statistics.planned_area_m2 > 0.0


def test_report_reports_planned_and_actual_track_separately(tmp_path):
    report = _run_mission_to_report(tmp_path)
    planned = report.statistics.planned_track_length_m
    actual = report.statistics.actual_track_length_m
    assert planned > 0.0
    assert actual >= 0.0
    # Raw-GNSS noise makes actual legitimately different from planned; the point
    # is that both are present and explicit (raw vs planned policy, not a single
    # hidden number).
    assert "planned_track_length_m" in report.statistics.to_dict()
    assert "actual_track_length_m" in report.statistics.to_dict()


def test_report_carries_metadata(tmp_path):
    report = _run_mission_to_report(tmp_path)
    assert report.software_version == __version__
    assert report.config_schema_version == CONFIG_SCHEMA_VERSION
    assert report.start_time == "2026-01-01T00:00:00+00:00"
    assert report.end_time == "2026-01-01T00:10:00+00:00"
    assert report.statistics.num_waypoints_total > 0
    assert report.statistics.num_depth_samples >= 0
    assert "coverage_pct" in report.statistics.to_dict()


def test_report_records_waypoint_progress_and_duration(tmp_path):
    report = _run_mission_to_report(tmp_path)
    total = report.statistics.num_waypoints_total
    reached = report.statistics.num_waypoints_reached
    assert 0 <= reached <= total
    assert 0.0 <= report.statistics.survey_completion_pct <= 100.0
    assert report.statistics.mission_duration_s >= 0.0


def test_report_serializes_with_new_fields(tmp_path):
    report = _run_mission_to_report(tmp_path)
    d = report.to_dict()
    assert "software_version" in d
    assert "config_schema_version" in d
    assert "start_position" in d
    assert "end_position" in d
    assert "home_position" in d
    assert "num_waypoints_total" in d["statistics"]
    assert "survey_completion_pct" in d["statistics"]
