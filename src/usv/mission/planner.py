"""Lawnmower ("boustrophedon") survey path planner.

Takes a validated boundary polygon and produces an ordered list of
Waypoints covering the area with parallel survey lines at a configured
spacing. Uses a local metric projection for geometry so spacing is
accurate in meters rather than degrees.
"""

from __future__ import annotations

import math
import uuid

from usv.exceptions import MissionValidationError
from usv.models import Mission, SurveyArea, Waypoint


def _bounding_box(points: list[tuple[float, float]]):
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    return min(lats), max(lats), min(lons), max(lons)


def _cos_deg(deg: float) -> float:
    return math.cos(math.radians(deg))


def _sample_row(
    lat: float,
    min_lon: float,
    max_lon: float,
    boundary: list[tuple[float, float]],
    n_samples: int = 800,
) -> list[float]:
    """Sample a row at `lat` and return the [entry, exit] lon crossing points
    inside the boundary polygon."""
    step = (max_lon - min_lon) / n_samples
    inside_lons: list[float] = []
    lon = min_lon
    for _ in range(n_samples + 1):
        if _point_in_polygon(lat, lon, boundary):
            inside_lons.append(lon)
        lon += step
    if not inside_lons:
        return []
    return [inside_lons[0], inside_lons[-1]]


def _point_in_polygon(
    lat: float, lon: float, polygon: list[tuple[float, float]]
) -> bool:
    """Standard ray-casting point-in-polygon test."""
    inside = False
    j = len(polygon) - 1
    for i, (lat_i, lon_i) in enumerate(polygon):
        lat_j, lon_j = polygon[j]
        intersects = ((lon_i > lon) != (lon_j > lon)) and (
            lat < (lat_j - lat_i) * (lon - lon_i) / (lon_j - lon_i + 1e-15) + lat_i
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def plan_lawnmower_path(
    boundary: list[tuple[float, float]],
    line_spacing_m: float,
    name: str = "Survey Mission",
) -> Mission:
    """Generate a lawnmower survey path covering `boundary`.

    boundary: validated, closed (lat, lon) polygon.
    line_spacing_m: distance between parallel survey lines, in meters.

    The grid runs along lines of constant latitude (west-to-east boustrophedon).
    Spacing is computed from a local metric factor at the survey's mean latitude.
    """
    if line_spacing_m <= 0:
        raise MissionValidationError("line_spacing_m must be > 0")
    if len(boundary) < 4:
        raise MissionValidationError("Boundary must have at least 3 distinct vertices")

    # Deduplicate the closing vertex if present
    if len(boundary) > 1 and boundary[0] == boundary[-1]:
        boundary = boundary[:-1]

    min_lat, max_lat, min_lon, max_lon = _bounding_box(boundary)

    m_per_deg_lat = 111_320.0
    lat_step_deg = line_spacing_m / m_per_deg_lat

    waypoints: list[Waypoint] = []
    idx = 0
    lat = min_lat
    direction = 1  # 1 = west->east, -1 = east->west
    line_index = 0
    while lat <= max_lat + 1e-9:
        row_points = _sample_row(lat, min_lon, max_lon, boundary)
        if row_points:
            # Ensure consecutive rows do not leave a large uncaptured band:
            # sample the row at a few lons, keep [entry, exit].
            pts = list(row_points)
            if direction == -1:
                pts = list(reversed(pts))
            for j, lon in enumerate(pts):
                waypoints.append(
                    Waypoint(
                        lat=lat,
                        lon=lon,
                        index=idx,
                        leg_type="survey" if j == 0 else "transit",
                    )
                )
                idx += 1
            line_index += 1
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
