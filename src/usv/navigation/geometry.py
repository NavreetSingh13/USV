"""Navigation geometry utilities: distance, bearing, heading error,
cross-track error, and lookahead guidance."""

from __future__ import annotations

import math

from usv.gis.coords import haversine_m


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing from point 1 to point 2, in degrees [0, 360)."""
    y = math.sin(math.radians(lon2 - lon1)) * math.cos(math.radians(lat2))
    x = math.cos(math.radians(lat1)) * math.sin(math.radians(lat2)) - math.sin(
        math.radians(lat1)
    ) * math.cos(math.radians(lat2)) * math.cos(math.radians(lon2 - lon1))
    return math.degrees(math.atan2(y, x)) % 360.0


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return haversine_m(lat1, lon1, lat2, lon2)


def heading_error_deg(current_heading_deg: float, target_bearing_deg: float) -> float:
    """Signed smallest heading error in degrees, range [-180, 180].
    Positive means turn right (clockwise)."""
    return ((target_bearing_deg - current_heading_deg + 180) % 360) - 180


def cross_track_error_m(
    lat: float,
    lon: float,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
) -> float:
    """Signed cross-track error in meters perpendicular to the path segment.
    Positive = to the right of the path from start to end."""
    seg_bearing = bearing_deg(start_lat, start_lon, end_lat, end_lon)
    pt_bearing = bearing_deg(start_lat, start_lon, lat, lon)
    dist = distance_m(start_lat, start_lon, lat, lon)
    angle = math.radians(pt_bearing - seg_bearing)
    return math.sin(angle) * dist


def lookahead_point(
    lat: float,
    lon: float,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    lookahead_m: float,
) -> tuple[float, float] | None:
    """Return the point along segment [start,end] that is `lookahead_m` from
    the vehicle position, or None if the vehicle is beyond the end point."""
    seg_len = distance_m(start_lat, start_lon, end_lat, end_lon)
    if seg_len <= 0:
        return None
    f = lookahead_m / seg_len
    lat_out = start_lat + f * (end_lat - start_lat)
    lon_out = start_lon + f * (end_lon - start_lon)
    return lat_out, lon_out


def along_track_distance_m(
    lat: float,
    lon: float,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
) -> float:
    """Signed distance along the path [start,end] from start, in meters."""
    seg_bearing = bearing_deg(start_lat, start_lon, end_lat, end_lon)
    pt_bearing = bearing_deg(start_lat, start_lon, lat, lon)
    dist = distance_m(start_lat, start_lon, lat, lon)
    angle = math.radians(pt_bearing - seg_bearing)
    return math.cos(angle) * dist
