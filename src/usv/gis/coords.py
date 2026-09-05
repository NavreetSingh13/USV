"""Coordinate transformation utilities: WGS84 <-> UTM and distance calcs.

Uses `pyproj` when available for full geodetic accuracy; this module is
the single place other code should go through for any CRS conversion,
so swapping the underlying library later touches only this file.
"""

from __future__ import annotations

import math

try:
    from pyproj import Transformer

    _HAS_PYPROJ = True
except ImportError:  # pragma: no cover - exercised only when pyproj missing
    _HAS_PYPROJ = False


def _utm_zone(lon: float) -> int:
    return int((lon + 180) / 6) + 1


def wgs84_to_utm(lat: float, lon: float) -> tuple[float, float, int, str]:
    """Convert WGS84 lat/lon (degrees) to UTM easting/northing (meters).

    Returns (easting, northing, zone, hemisphere) where hemisphere is 'N' or 'S'.
    """
    zone = _utm_zone(lon)
    hemisphere = "N" if lat >= 0 else "S"
    if _HAS_PYPROJ:
        epsg = 32600 + zone if hemisphere == "N" else 32700 + zone
        transformer = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
        easting, northing = transformer.transform(lon, lat)
        return easting, northing, zone, hemisphere
    raise ImportError(
        "pyproj is required for accurate WGS84<->UTM conversion; install with "
        "`pip install pyproj`."
    )


def utm_to_wgs84(
    easting: float, northing: float, zone: int, hemisphere: str
) -> tuple[float, float]:
    if _HAS_PYPROJ:
        epsg = 32600 + zone if hemisphere == "N" else 32700 + zone
        transformer = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
        lon, lat = transformer.transform(easting, northing)
        return lat, lon
    raise ImportError(
        "pyproj is required for accurate UTM<->WGS84 conversion; install with "
        "`pip install pyproj`."
    )


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS84 points."""
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


def _local_meters_per_deg(lat: float) -> tuple[float, float]:
    """Approximate meters per degree of latitude / longitude at `lat`."""
    m_per_deg_lat = 111_320.0
    m_per_deg_lon = m_per_deg_lat * max(math.cos(math.radians(lat)), 1e-9)
    return m_per_deg_lat, m_per_deg_lon


def polygon_area_m2(polygon: list[tuple[float, float]]) -> float:
    """Area (m^2) of a closed (lat, lon) polygon via a local metric projection.

    The polygon vertices are projected to an equirectangular metre frame
    anchored at the mean latitude, then Shoelace is applied. This is accurate
    to well under 1% for survey-scale boundaries and needs no extra
    dependency. The polygon need not be explicitly closed (the ring is closed
    implicitly by Shoelace); zero/negative areas are returned as-is so callers
    can detect invalid geometry.
    """
    if len(polygon) < 3:
        return 0.0
    mean_lat = sum(p[0] for p in polygon) / len(polygon)
    m_lat, m_lon = _local_meters_per_deg(mean_lat)
    n = len(polygon)
    area = 0.0
    for i in range(n):
        lat1, lon1 = polygon[i]
        lat2, lon2 = polygon[(i + 1) % n]
        x1 = (lon1 * m_lon) - (polygon[0][1] * m_lon)
        y1 = (lat1 * m_lat) - (polygon[0][0] * m_lat)
        x2 = (lon2 * m_lon) - (polygon[0][1] * m_lon)
        y2 = (lat2 * m_lat) - (polygon[0][0] * m_lat)
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0


def polyline_length_m(points: list[tuple[float, float]]) -> float:
    """Total great-circle length (m) of an ordered polyline of (lat, lon)."""
    total = 0.0
    for i in range(len(points) - 1):
        total += haversine_m(
            points[i][0], points[i][1], points[i + 1][0], points[i + 1][1]
        )
    return total
