"""Tests for the lawnmower planner's orientation and margin options."""

import pytest

from usv.exceptions import MissionValidationError
from usv.gis.coords import polygon_area_m2, polyline_length_m
from usv.mission.planner import plan_lawnmower_path

BOUNDARY = [
    (37.8195, -122.4790),
    (37.8195, -122.4770),
    (37.8210, -122.4770),
    (37.8210, -122.4790),
]


def test_planner_sets_orientation_and_margin_fields():
    m = plan_lawnmower_path(BOUNDARY, 50.0, orientation_deg=30.0, margin_m=5.0)
    assert m.survey_orientation_deg == 30.0
    assert m.boundary_margin_m == 5.0


def test_oriented_plan_still_produces_waypoints():
    m = plan_lawnmower_path(BOUNDARY, 50.0, orientation_deg=45.0)
    assert len(m.waypoints) > 0
    # All waypoints should lie within/near the original boundary extent.
    lats = [w.lat for w in m.waypoints]
    lons = [w.lon for w in m.waypoints]
    assert min(lats) >= 37.8190
    assert max(lats) <= 37.8215
    assert min(lons) >= -122.4800
    assert max(lons) <= -122.4760


def test_margin_insets_plan_area():
    no_margin = plan_lawnmower_path(BOUNDARY, 20.0, margin_m=0.0)
    margin = plan_lawnmower_path(BOUNDARY, 20.0, margin_m=15.0)
    span_no = max(w.lat for w in no_margin.waypoints) - min(
        w.lat for w in no_margin.waypoints
    )
    span_margin = max(w.lat for w in margin.waypoints) - min(
        w.lat for w in margin.waypoints
    )
    # The margined plan should be inset — smaller lat (cross-line) span.
    assert span_margin < span_no


def test_planner_lat_spacing_matches_requested():
    m = plan_lawnmower_path(BOUNDARY, 60.0)
    if len(m.waypoints) < 4:
        pytest.skip("not enough rows to compare spacing")
    lats = sorted({round(w.lat, 7) for w in m.waypoints if w.leg_type == "survey"})
    if len(lats) >= 2:
        gap = abs(lats[1] - lats[0])
        # 60 m / (111320 m per deg) ~= 0.000539 deg
        expected = 60.0 / 111320.0
        assert gap == pytest.approx(expected, rel=0.5)


def test_planner_rejects_zero_spacing():
    with pytest.raises(MissionValidationError):
        plan_lawnmower_path(BOUNDARY, 0.0)


def test_planner_rejects_degenerate_boundary():
    with pytest.raises(MissionValidationError):
        plan_lawnmower_path([(1.0, 1.0), (1.0, 1.0), (1.0, 1.0)], 50.0)


def test_planned_track_length_monotonic_with_area():
    m1 = plan_lawnmower_path(BOUNDARY, 30.0)
    m2 = plan_lawnmower_path(BOUNDARY, 80.0)
    l1 = polyline_length_m([(w.lat, w.lon) for w in m1.waypoints])
    l2 = polyline_length_m([(w.lat, w.lon) for w in m2.waypoints])
    assert l1 > l2


def test_area_function_consistent_with_planner_survey_area():
    m = plan_lawnmower_path(BOUNDARY, 50.0)
    area = polygon_area_m2([(lat, lon) for lat, lon in m.survey_area.polygon])
    assert area > 0.0
