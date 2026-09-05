"""Simulation-level test: runs a complete mission through the Application
layer exactly the way `main.py` / `examples/run_simulation.py` do, using a
real (temporary) KML boundary file end to end. Slower and broader in scope
than the unit/integration tests — this is the "does the whole app actually
work" check.
"""

from pathlib import Path

from usv.application import Application, ApplicationPaths, AppLifecycleState

SAMPLE_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document><Placemark><Polygon><outerBoundaryIs><LinearRing>
  <coordinates>
  -122.4790,37.8195,0 -122.4770,37.8195,0 -122.4770,37.8210,0 -122.4790,37.8210,0 -122.4790,37.8195,0
  </coordinates>
  </LinearRing></outerBoundaryIs></Polygon></Placemark></Document>
</kml>"""


def test_full_simulated_mission_runs_and_reports(tmp_path: Path):
    boundary_path = tmp_path / "boundary.kml"
    boundary_path.write_text(SAMPLE_KML)

    paths = ApplicationPaths(
        config_path=Path("config/default.yaml"),
        missions_dir=tmp_path / "missions",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )
    app = Application(paths, simulate=True)
    app.initialize()
    assert app.state == AppLifecycleState.READY

    app.load_mission_from_kml(boundary_path, line_spacing_m=25.0)
    assert app.state == AppLifecycleState.MISSION_LOADED
    assert app.mission is not None and len(app.mission.waypoints) > 0

    report_path = app.run_mission(max_steps=20000, dt=0.1)
    assert report_path.exists()
    assert app.state == AppLifecycleState.COMPLETED

    app.shutdown()
    assert app.state == AppLifecycleState.SHUTDOWN
