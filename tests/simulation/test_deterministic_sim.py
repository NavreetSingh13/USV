"""Deterministic end-to-end simulation tests.

Verifies two properties required for honest simulation engineering:

1. **Reproducibility**: the same configuration/seed produces identical
   mission reports (the simulation must be deterministic and seeded).
2. **Progress**: a full simulated mission completes and reports meaningful,
   non-zero planned statistics (planned area / track length).

These run the full Application layer exactly like `main.py --simulate`.
"""

from pathlib import Path

from usv.application import Application, ApplicationPaths

SAMPLE_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document><Placemark><Polygon><outerBoundaryIs><LinearRing>
  <coordinates>
  -122.4790,37.8195,0 -122.4770,37.8195,0 -122.4770,37.8210,0 -122.4790,37.8210,0 -122.4790,37.8195,0
  </coordinates>
  </LinearRing></outerBoundaryIs></Polygon></Placemark></Document>
</kml>"""


def _run(tmp_path: Path) -> dict:
    cfg_path = Path("config/default.yaml")

    paths = ApplicationPaths(
        config_path=cfg_path,
        missions_dir=tmp_path / "missions",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )
    app = Application(paths, simulate=True)
    app.initialize()
    boundary = tmp_path / "boundary.kml"
    boundary.write_text(SAMPLE_KML)
    app.load_mission_from_kml(boundary, line_spacing_m=50.0)
    app.run_mission(max_steps=20000, dt=0.1)
    report = app.executor.build_report(
        "2026-01-01T00:00:00+00:00", "2026-01-01T00:10:00+00:00"
    )
    app.shutdown()
    return report.to_dict()


def test_simulated_mission_is_deterministic(tmp_path: Path):
    run_a = _run(tmp_path)
    run_b = _run(tmp_path)
    # Mission IDs are random UUIDs by design; every *measured* field must be
    # bit-identical across runs given the same simulated seed.
    assert run_a["statistics"] == run_b["statistics"]
    assert run_a["final_state"] == run_b["final_state"]
    assert run_a["software_version"] == run_b["software_version"]
    assert run_a["statistics"]["planned_area_m2"] > 0.0


def test_simulated_mission_reports_planned_metrics(tmp_path: Path):
    d = _run(tmp_path)
    stats = d["statistics"]
    assert stats["planned_area_m2"] > 0.0
    assert stats["planned_track_length_m"] > 0.0
    assert stats["num_waypoints_total"] > 0
    assert d["software_version"]  # non-empty
    assert d["config_schema_version"] > 0
