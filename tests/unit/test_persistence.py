import pytest

from usv.models import (
    DepthRecord,
    GNSSRecord,
    HealthStatus,
    Mission,
    MissionReport,
    SurveyArea,
    SurveyStatistics,
    Waypoint,
)
from usv.persistence import USVDatabase


def _mission():
    area = SurveyArea(polygon=[[37.0, -122.0], [37.0, -122.01]])
    return Mission(
        id="m-1",
        name="Test Survey",
        survey_area=area,
        waypoints=[
            Waypoint(lat=37.0, lon=-122.0, index=0),
            Waypoint(lat=37.01, lon=-122.0, index=1),
        ],
        line_spacing_m=5.0,
    )


def test_store_and_query_mission(tmp_path):
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    mission = _mission()
    db.store_mission(mission)
    db.close()

    # Re-open and verify schema/rows exist
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    assert db.query_gnss("m-1") == []
    db.close()


def test_record_and_query_gnss(tmp_path):
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    db.store_mission(_mission())
    recs = [
        GNSSRecord(
            timestamp=f"2026-01-01T00:00:0{i}+00:00",
            lat=37.0 + i * 0.001,
            lon=-122.0,
            alt_m=0.0,
            fix_quality=1,
            hdop=1.0,
            num_sats=10,
        )
        for i in range(3)
    ]
    for r in recs:
        db.record_gnss("m-1", r)
    db.close()

    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    assert db.count_gnss("m-1") == 3
    out = db.query_gnss("m-1")
    assert out[2].lat == pytest.approx(37.002)
    db.close()


def test_record_and_query_depth(tmp_path):
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    db.store_mission(_mission())
    rec = DepthRecord(
        timestamp="2026-01-01T00:00:00+00:00", depth_m=4.5, lat=37.0, lon=-122.0
    )
    db.record_depth("m-1", rec)
    db.close()
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    assert db.count_depth("m-1") == 1
    assert db.query_depth("m-1")[0].depth_m == 4.5
    db.close()


def test_record_health_event(tmp_path):
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    db.store_mission(_mission())
    hs = HealthStatus(
        timestamp="2026-01-01T00:00:00+00:00",
        subsystem="gnss",
        status="FAULT",
        fault_code="GNSS_LOST",
        message="fix lost",
    )
    db.record_health("m-1", hs)
    db.close()


def test_store_report(tmp_path):
    db = USVDatabase(tmp_path / "usv.db")
    db.connect()
    db.store_mission(_mission())
    stats = SurveyStatistics(
        planned_area_m2=1000.0,
        covered_area_m2=900.0,
        planned_track_length_m=500.0,
        actual_track_length_m=480.0,
        num_depth_samples=100,
        avg_depth_m=4.0,
    )
    report = MissionReport(
        mission_id="m-1",
        start_time="2026-01-01T00:00:00+00:00",
        end_time="2026-01-01T01:00:00+00:00",
        statistics=stats,
        final_state="COMPLETED",
    )
    db.store_report(report)
    db.close()
