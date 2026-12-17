import pytest
from usv.navigation.geometry import (
    along_track_distance_m,
    bearing_deg,
    cross_track_error_m,
    distance_m,
    heading_error_deg,
    lookahead_point,
)


def test_bearing_deg_north():
    # Due north from equator point
    assert bearing_deg(0.0, 0.0, 1.0, 0.0) == pytest.approx(0.0, abs=1.0)


def test_bearing_deg_east():
    assert bearing_deg(10.0, 0.0, 10.0, 1.0) == pytest.approx(90.0, abs=1.0)


def test_bearing_deg_wraps_to_360():
    b = bearing_deg(0.0, 0.0, -1.0, 0.0)
    assert 0.0 <= b < 360.0
    assert b == pytest.approx(180.0, abs=1.0)


def test_distance_m_matches_gis():
    from usv.gis.coords import haversine_m

    d = distance_m(37.0, -122.0, 37.1, -122.0)
    assert d == pytest.approx(haversine_m(37.0, -122.0, 37.1, -122.0), abs=1e-9)


def test_distance_m_zero():
    assert distance_m(10.0, 20.0, 10.0, 20.0) == 0.0


def test_heading_error_deg_sign():
    # Heading 0, target 90 -> must turn +90 (right/clockwise)
    assert heading_error_deg(0.0, 90.0) == pytest.approx(90.0)
    # Heading 0, target 270 -> -90
    assert heading_error_deg(0.0, 270.0) == pytest.approx(-90.0)
    # Heading 350, target 10 -> +20
    assert heading_error_deg(350.0, 10.0) == pytest.approx(20.0)


def test_heading_error_deg_range():
    for h in range(0, 360, 30):
        for t in range(0, 360, 30):
            e = heading_error_deg(h, t)
            assert -180.0 <= e <= 180.0


def test_cross_track_error_on_path_is_zero():
    lat, lon = 37.0, -122.0
    err = cross_track_error_m(lat, lon, lat, lon, lat, lon + 0.01)
    assert err == pytest.approx(0.0, abs=1e-6)


def test_cross_track_error_off_path():
    # Straight EAST path (end is east of start); point NORTH => port/left => negative.
    # Convention: positive = to the RIGHT of the path from start to end.
    err = cross_track_error_m(37.001, -122.0, 37.0, -122.0, 37.0, -121.99)
    assert err < 0.0
    # 0.001 deg latitude is ~111 m.
    assert err == pytest.approx(-111.0, abs=5.0)


def test_cross_track_error_positive_to_the_right():
    # East path, point SOUTH => starboard/right => positive.
    err = cross_track_error_m(36.999, -122.0, 37.0, -122.0, 37.0, -121.99)
    assert err > 0.0


def test_lookahead_point_within_segment():
    pt = lookahead_point(37.0, -122.0, 37.0, -122.0, 37.0, -122.02, 500.0)
    assert pt is not None
    # Moving east => longitude decreases numerically from -122.0
    assert pt[1] < -122.0


def test_lookahead_point_short_segment_returns_none():
    assert lookahead_point(37.0, -122.0, 37.0, -122.0, 37.0, -122.0, 10.0) is None


def test_along_track_distance_positive():
    d = along_track_distance_m(37.0, -122.01, 37.0, -122.0, 37.0, -122.2)
    assert d > 0.0
