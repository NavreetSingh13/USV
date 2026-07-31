"""Lawnmower ("boustrophedon") survey path planner.

Takes a validated boundary polygon and produces an ordered list of
Waypoints covering the area with parallel survey lines at a configured
spacing. This is a reference-quality planner intended to be swappable
behind the same function signature for future strategies (contour-following,
adaptive re-survey, etc. — see design spec section 10).
"""
from __future__ import annotations

import uuid
from typing import List, Tuple

from usv.exceptions import MissionValidationError
from usv.models import Mission, SurveyArea, Waypoint


def _bounding_box(points: List[Tuple[float, float]]):
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    return min(lats), max(lats), min(lons), max(lons)


def _point_in_polygon(lat: float, lon: float, polygon: List[Tuple[float, float]]) -> bool:
    """Standard ray-casting point-in-polygon test."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        lat_i, lon_i = polygon[i]
        lat_j, lon_j = polygon[j]
        intersects = ((lon_i > lon) != (lon_j > lon)) and (
            lat < (lat_j - lat_i) * (lon - lon_i) / (lon_j - lon_i + 1e-15) + lat_i
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def plan_lawnmower_path(
    boundary: List[Tuple[float, float]],
    line_spacing_m: float,
    name: str = "Survey Mission",
) -> Mission:
    """Generate a lawnmower survey path covering `boundary`.

    boundary: validated, closed (lat, lon) polygon.
    line_spacing_m: distance between parallel survey lines, in meters.
    """
    if line_spacing_m <= 0:
        raise MissionValidationError("line_spacing_m must be > 0")
    if len(boundary) < 4:
        raise MissionValidationError("Boundary must have at least 3 distinct vertices")

    min_lat, max_lat, min_lon, max_lon = _bounding_box(boundary)

    # Approximate meters-per-degree at the survey area's mean latitude.
    mean_lat = (min_lat + max_lat) / 2.0
    m_per_deg_lat = 111_320.0
    m_per_deg_lon = 111_320.0 * max(0.05, abs(_cos_deg(mean_lat)))

    lat_step_deg = line_spacing_m / m_per_deg_lat
    waypoints: List[Waypoint] = []
    idx = 0
    lat = min_lat
    direction = 1  # 1 = west->east, -1 = east->west
    while lat <= max_lat:
        row_points = _sample_row(lat, min_lon, max_lon, boundary)
        if row_points:
            if direction == -1:
                row_points = list(reversed(row_points))
            for lon in row_points:
                waypoints.append(Waypoint(lat=lat, lon=lon, index=idx, leg_type="survey"))
                idx += 1
        lat += lat_step_deg
        direction *= -1

    if not waypoints:
        raise MissionValidationError(
            "Lawnmower planner produced zero waypoints — check boundary and spacing"
        )

    survey_area = SurveyArea(polygon=[[lat, lon] for lat, lon in boundary])
    return Mission(
        id=str(uuid.uuid4()),
        name=name,
        survey_area=survey_area,
        waypoints=waypoints,
        line_spacing_m=line_spacing_m,
    )


def _cos_deg(deg: float) -> float:
    import math

    return math.cos(math.radians(deg))


def _sample_row(
    lat: float, min_lon: float, max_lon: float, boundary: List[Tuple[float, float]], n_samples: int = 400
) -> List[float]:
    """Sample a row at `lat` and return the [entry, exit] lon crossing points
    inside the boundary polygon (assumes a single-crossing convex-ish region
    per row; sufficient for typical survey polygons)."""
    step = (max_lon - min_lon) / n_samples
    inside_lons = []
    lon = min_lon
    for _ in range(n_samples + 1):
        if _point_in_polygon(lat, lon, boundary):
            inside_lons.append(lon)
        lon += step
    if not inside_lons:
        return []
    return [inside_lons[0], inside_lons[-1]]
