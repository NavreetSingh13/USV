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
