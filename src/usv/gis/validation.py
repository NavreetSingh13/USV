"""Boundary polygon validation and repair.

Uses shapely when available for robust validation/repair (self-intersection
fixing via buffer(0), duplicate point removal, minimum-vertex checks);
falls back to lightweight pure-Python checks otherwise.
"""
from __future__ import annotations

from typing import List, Tuple

from usv.exceptions import MissionValidationError

try:
    from shapely.geometry import Polygon
    from shapely.validation import explain_validity

    _HAS_SHAPELY = True
except ImportError:  # pragma: no cover
    _HAS_SHAPELY = False


def validate_and_repair_polygon(
    points: List[Tuple[float, float]],
) -> List[Tuple[float, float]]:
    """Validate a (lat, lon) polygon and attempt automatic repair.

    Raises MissionValidationError if the polygon cannot be repaired into
    a valid simple polygon with >= 3 vertices.
    """
    if len(points) < 3:
        raise MissionValidationError("Survey boundary must have at least 3 vertices")

    # Remove consecutive duplicate points.
    deduped = [points[0]]
    for p in points[1:]:
        if p != deduped[-1]:
            deduped.append(p)
    points = deduped

    if len(points) < 3:
        raise MissionValidationError(
            "Survey boundary has fewer than 3 unique vertices after deduplication"
        )

    if not _HAS_SHAPELY:
        # Minimal fallback: just ensure the ring is closed.
        if points[0] != points[-1]:
            points = points + [points[0]]
        return points

    # shapely expects (x, y) = (lon, lat)
    xy = [(lon, lat) for lat, lon in points]
    poly = Polygon(xy)

    if not poly.is_valid:
        repaired = poly.buffer(0)
        if repaired.is_empty or repaired.geom_type != "Polygon":
            raise MissionValidationError(
                f"Survey boundary is invalid and could not be repaired: "
                f"{explain_validity(poly)}"
            )
        poly = repaired

    if poly.area <= 0:
        raise MissionValidationError("Survey boundary has zero or negative area")

    repaired_coords = list(poly.exterior.coords)
    return [(lat, lon) for lon, lat in repaired_coords]
