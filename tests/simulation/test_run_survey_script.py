"""Guards `scripts/run_survey.py` — the KML-driven full-workflow test entry point.

Pulls the script in by path (it is not a package) and runs the identical
PHASE 1-6 mission core that ``main.py`` uses, with a simulated HAL and a
synthetic boundary KML. Verifies the exit code, the planned waypoints, and
the CSV/JSON outputs the operator uses for acceptance.
"""

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

SAMPLE_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document><Placemark><Polygon><outerBoundaryIs><LinearRing>
  <coordinates>
  -122.4790,37.8195,0 -122.4770,37.8195,0 -122.4770,37.8210,0 -122.4790,37.8210,0 -122.4790,37.8195,0
  </coordinates>
  </LinearRing></outerBoundaryIs></Polygon></Placemark></Document>
</kml>"""


def _load_run_survey():
    mod_path = REPO_ROOT / "scripts" / "run_survey.py"
    spec = importlib.util.spec_from_file_location("run_survey", mod_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_run_survey_drives_full_workflow(tmp_path):
    rs = _load_run_survey()
    kml = tmp_path / "survey.kml"
    kml.write_text(SAMPLE_KML, encoding="utf-8")

    code = rs.main(
        [
            str(kml),
            "--line-spacing",
            "25",
            "--max-steps",
            "20000",
            "--dt",
            "0.1",
            "--config",
            str(REPO_ROOT / "config" / "default.yaml"),
            "--out-dir",
            str(tmp_path / "output"),
            "--mission-dir",
            str(tmp_path / "missions"),
            "--logs-dir",
            str(tmp_path / "logs"),
        ]
    )

    assert code == 0
    mission_ids = [p.name for p in (tmp_path / "output" / "csv").iterdir()]
    assert len(mission_ids) == 1
    mission_id = mission_ids[0]
    csv_dir = tmp_path / "output" / "csv" / mission_id
    assert (csv_dir / "waypoints.csv").exists()
    assert (csv_dir / "telemetry.csv").exists()
    assert (csv_dir / "summary.csv").exists()
    assert (tmp_path / "output" / "reports" / f"{mission_id}.json").exists()
    summary = (csv_dir / "summary.csv").read_text(encoding="utf-8")
    assert "mission_id" in summary
    assert "auto_completed" in summary


def test_run_survey_rejects_missing_kml(tmp_path):
    rs = _load_run_survey()
    missing = tmp_path / "nope.kml"
    code = rs.main([str(missing), "--out-dir", str(tmp_path / "output")])
    assert code == 1
