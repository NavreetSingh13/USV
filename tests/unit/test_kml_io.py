from pathlib import Path

from usv.gis.kml_io import parse_kml_polygon, write_mission_kml
from usv.mission.planner import plan_lawnmower_path


SAMPLE_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <Polygon>
        <outerBoundaryIs>
          <LinearRing>
            <coordinates>
              -122.4790,37.8195,0
              -122.4770,37.8195,0
              -122.4770,37.8210,0
              -122.4790,37.8210,0
              -122.4790,37.8195,0
            </coordinates>
          </LinearRing>
        </outerBoundaryIs>
      </Polygon>
    </Placemark>
  </Document>
</kml>
"""


def test_parse_kml_polygon(tmp_path: Path):
    kml_path = tmp_path / "boundary.kml"
    kml_path.write_text(SAMPLE_KML)
    points = parse_kml_polygon(kml_path)
    assert len(points) == 5
    lat, lon = points[0]
    assert abs(lat - 37.8195) < 1e-6
    assert abs(lon - (-122.4790)) < 1e-6


def test_plan_and_export_mission_kml(tmp_path: Path):
    kml_path = tmp_path / "boundary.kml"
    kml_path.write_text(SAMPLE_KML)
    boundary = parse_kml_polygon(kml_path)
    mission = plan_lawnmower_path(boundary, line_spacing_m=50.0, name="Test Survey")
    assert len(mission.waypoints) > 0

    out_path = tmp_path / "mission.kml"
    write_mission_kml(mission, out_path)
    assert out_path.exists()
    assert out_path.stat().st_size > 0
