import pytest

from usv.exceptions import MissionValidationError
from usv.gis.coords import haversine_m
from usv.gis.validation import validate_and_repair_polygon


def test_valid_square_polygon_passes():
    square = [(0.0, 0.0), (0.0, 0.001), (0.001, 0.001), (0.001, 0.0)]
    repaired = validate_and_repair_polygon(square)
    assert len(repaired) >= 3


def test_too_few_points_raises():
    with pytest.raises(MissionValidationError):
        validate_and_repair_polygon([(0.0, 0.0), (0.0, 0.001)])


def test_haversine_zero_distance():
    assert haversine_m(1.0, 1.0, 1.0, 1.0) == 0.0


def test_haversine_known_distance_approx():
    # ~1 degree of latitude is about 111.2 km
    d = haversine_m(0.0, 0.0, 1.0, 0.0)
    assert 110_000 < d < 112_000
