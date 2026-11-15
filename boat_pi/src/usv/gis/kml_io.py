"""KML import/export for survey boundaries and planned missions.

Reading uses only the standard library (xml.etree) so a basic boundary
polygon can be imported with zero extra dependencies; KMZ/GeoJSON/Shapefile
support is intentionally layered on top via optional imports (fiona/shapely)
so the core import path stays dependency-light per the design spec.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from usv.exceptions import GISError
from usv.models import Mission

_KML_NS = "{http://www.opengis.net/kml/2.2}"


def parse_kml_polygon(path: str | Path) -> list[tuple[float, float]]:
    """Parse the first Polygon's outer boundary from a KML file.

    Returns a list of (lat, lon) tuples. Raises GISError on malformed KML
    or if no polygon coordinates are found. Only ``.kml`` is supported —
    the zipped ``.kmz`` container format is rejected explicitly.
    """
    path = Path(path)
    if not path.exists():
        raise GISError(f"KML file not found: {path}")

    if path.suffix.lower() == ".kmz":
        raise GISError(
            f"'{path.name}': KMZ (zipped KML) is not supported — "
            "unzip it and pass the inner .kml file."
        )

    try:
        tree = ET.parse(path)
    except ET.ParseError as e:
        raise GISError(f"Malformed KML in {path}: {e}") from e

    root = tree.getroot()
    coords_el = root.find(
        f".//{_KML_NS}Polygon//{_KML_NS}outerBoundaryIs//{_KML_NS}coordinates"
    )
    if coords_el is None or not coords_el.text:
        raise GISError(f"No polygon coordinates found in {path}")

    points: list[tuple[float, float]] = []
    for token in coords_el.text.strip().split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        lon, lat = float(parts[0]), float(parts[1])
        points.append((lat, lon))

    if len(points) < 3:
        raise GISError(f"Polygon in {path} has fewer than 3 vertices")

    return points


def write_mission_kml(mission: Mission, path: str | Path) -> None:
    """Export a planned mission (survey area + waypoints) as a KML file."""
    path = Path(path)
    kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = mission.name

    # Boundary polygon placemark
    boundary_pm = ET.SubElement(doc, "Placemark")
    ET.SubElement(boundary_pm, "name").text = "Survey Boundary"
    polygon = ET.SubElement(boundary_pm, "Polygon")
    outer = ET.SubElement(polygon, "outerBoundaryIs")
    ring = ET.SubElement(outer, "LinearRing")
    coord_str = " ".join(f"{lon},{lat},0" for lat, lon in mission.survey_area.polygon)
    ET.SubElement(ring, "coordinates").text = coord_str

    # Planned track as a LineString + individual waypoint placemarks
    track_pm = ET.SubElement(doc, "Placemark")
    ET.SubElement(track_pm, "name").text = "Planned Survey Track"
    linestring = ET.SubElement(track_pm, "LineString")
    track_coords = " ".join(f"{wp.lon},{wp.lat},0" for wp in mission.waypoints)
    ET.SubElement(linestring, "coordinates").text = track_coords

    for wp in mission.waypoints:
        wp_pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(wp_pm, "name").text = f"WP{wp.index}"
        point = ET.SubElement(wp_pm, "Point")
        ET.SubElement(point, "coordinates").text = f"{wp.lon},{wp.lat},0"

    ET.ElementTree(kml).write(path, encoding="utf-8", xml_declaration=True)
