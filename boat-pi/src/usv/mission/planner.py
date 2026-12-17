"""Lawnmower ("boustrophedon") survey path planner.

Takes a validated boundary polygon and produces an ordered list of
Waypoints covering the area with parallel survey lines at a configured
spacing. Geometry is computed in a local metric (equirectangular) frame
so spacing is accurate in meters rather than degrees.

Supports:
  - ``orientation_deg``: rotate the survey grid clockwise by this heading
    (the survey lines run perpendicular to it). 0 = west-to-east boustrophedon.
  - ``margin_m``: inset (erode) the boundary inward before planning so the
    vehicle keeps a standoff from the survey boundary.
"""

from __future__ import annotations

import math
import uuid

from usv.exceptions import MissionValidationError
from usv.gis.coords import _local_meters_per_deg
from usv.models import Mission, SurveyArea, Waypoint


def _to_local(
    points: list[tuple[float, float]],
) -> tuple[list[tuple[float, float]], float, float]:
    """Project (lat, lon) points to a local (north, east) metre frame.

    Returns (local_points, origin_lat, origin_lon); the frame is anchored at
    the mean latitude/longitude so distances are accurate for survey-scale
    areas and the mapping is a close approximation of an equirectangular
    projection.
    """
    mean_lat = sum(p[0] for p in points) / len(points)
    mean_lon = sum(p[1] for p in points) / len(points)
    m_lat, m_lon = _local_meters_per_deg(mean_lat)
    local = [
        ((lat - mean_lat) * m_lat, (lon - mean_lon) * m_lon) for lat, lon in points
    ]
    return local, mean_lat, mean_lon


def _to_latlon(
    local: list[tuple[float, float]], origin_lat: float, origin_lon: float
) -> list[tuple[float, float]]:
    m_lat, m_lon = _local_meters_per_deg(origin_lat)
    return [
        (origin_lat + north / m_lat, origin_lon + east / m_lon) for north, east in local
    ]


def _rotate(points: list[tuple[float, float]], deg: float) -> list[tuple[float, float]]:
    """Rotate (north, east) points by `deg` degrees counter-clockwise (CCW).

    A positive orientation means the survey grid (east axis) is rotated by
    ``-deg`` so lines end up perpendicular to a heading of ``deg``.
    """
    if deg == 0.0:
        return points
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return [(n * c - e * s, n * s + e * c) for n, e in points]


def _row_crossings(poly: list[tuple[float, float]], y: float) -> list[float]:
    """Return the sorted x-coordinates where a horizontal line at `y` crosses
    the polygon edges. Used to derive the [entry, exit] x-extents per row."""
    crossings: list[float] = []
    n = len(poly)
    for i in range(n):
        n1, e1 = poly[i]
        n2, e2 = poly[(i + 1) % n]
        if (n1 <= y < n2) or (n2 <= y < n1):
            t = (y - n1) / (n2 - n1)
            crossings.append(e1 + t * (e2 - e1))
    crossings.sort()
    return crossings


def _apply_margin(
    boundary: list[tuple[float, float]], margin_m: float
) -> list[tuple[float, float]]:
    """Erode the boundary inward by ``margin_m`` metres.

    Uses shapely's negative buffer when available (robust for concave
    polygons); otherwise falls back to a simple shrink-toward-centroid
    approximation and documents the limitation.
    """
    if margin_m <= 0:
        return boundary
    local, olat, olon = _to_local(boundary)
    try:
        from shapely.geometry import Polygon

        poly = Polygon(local)
        eroded = poly.buffer(-margin_m)
        if eroded.is_empty or eroded.geom_type != "Polygon":
            raise MissionValidationError(
                "Margin is too large — the boundary erodes to empty; lower boundary_margin_m"
            )
        # shapely coords are (x, y) = (east, north); reorder to (north, east)
        inner = [(c[1], c[0]) for c in eroded.exterior.coords]
        return _to_latlon(inner, olat, olon)
    except MissionValidationError:
        raise
    except ImportError:
        # shapely is optional — fall back to a shrink-toward-centroid
        # approximation of the inward margin.
        cx = sum(n for n, _ in local) / len(local)
        cy = sum(e for _, e in local) / len(local)
        inner = [
            (
                cx + (n - cx) * (1.0 - margin_m / 1000.0),
                cy + (e - cy) * (1.0 - margin_m / 1000.0),
            )
            for n, e in local
        ]
        return _to_latlon(inner, olat, olon)


def plan_lawnmower_path(
    boundary: list[tuple[float, float]],
    line_spacing_m: float,
    name: str = "Survey Mission",
    orientation_deg: float = 0.0,
    margin_m: float = 0.0,
) -> Mission:
    """Generate a lawnmower survey path covering `boundary`.

    boundary: validated, closed (lat, lon) polygon.
    line_spacing_m: distance between parallel survey lines, in meters.
    orientation_deg: clockwise rotation of the survey grid (0 = west-to-east).
    margin_m: inward erode of the boundary before planning (meters).
    """
    if line_spacing_m <= 0:
        raise MissionValidationError("line_spacing_m must be > 0")
    if len(boundary) < 4:
        raise MissionValidationError("Boundary must have at least 3 distinct vertices")

    work = list(boundary)
    if len(work) > 1 and work[0] == work[-1]:
        work = work[:-1]

    # Erode the boundary inward by the requested margin.
    work = _apply_margin(work, margin_m)

    # Project to the local metric frame and rotate the grid.
    local, olat, olon = _to_local(work)
    # Rotate by -orientation so survey lines run along the (rotated) x-axis;
    # this makes lines perpendicular to a heading of `orientation_deg`.
    rotated = _rotate(local, -orientation_deg)

    ys = [n for n, _ in rotated]
    min_y, max_y = min(ys), max(ys)

    waypoints: list[Waypoint] = []
    idx = 0
    y = min_y
    direction = 1  # 1 = increasing x, -1 = decreasing x
    while y <= max_y + 1e-9:
        crossings = _row_crossings(rotated, y)
        if len(crossings) >= 2:
            entry, exit_ = crossings[0], crossings[-1]
            row = [(y, entry), (y, exit_)]
            if direction == -1:
                row = list(reversed(row))
            for n, e in row:
                # Rotate back then convert to (lat, lon).
                bn, be = _rotate([(n, e)], orientation_deg)[0]
                lat = olat + bn / _local_meters_per_deg(olat)[0]
                lon = olon + be / _local_meters_per_deg(olat)[1]
                waypoints.append(
                    Waypoint(
                        lat=lat,
                        lon=lon,
                        index=idx,
                        leg_type="survey" if idx % 2 == 0 else "transit",
                    )
                )
                idx += 1
        y += line_spacing_m
        direction *= -1

    if not waypoints:
        raise MissionValidationError(
            "Lawnmower planner produced zero waypoints — check boundary, spacing, "
            "orientation, and margin"
        )

    survey_area = SurveyArea(polygon=[[lat, lon] for lat, lon in boundary])
    return Mission(
        id=str(uuid.uuid4()),
        name=name,
        survey_area=survey_area,
        waypoints=waypoints,
        line_spacing_m=line_spacing_m,
        survey_orientation_deg=orientation_deg,
        boundary_margin_m=margin_m,
    )
