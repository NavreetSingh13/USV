"""Workflow-level test: exercises main.py's shared mission routine.

`_run_mission_workflow` is the exact function the GUI (background thread) and
headless (console) paths both call once a boundary KML is known. This guards
the phase-by-phase flow the operator sees: plan -> home -> checks -> arm ->
run -> CSV export with the mission ID.
"""

import time
from pathlib import Path
from types import SimpleNamespace

import main
from usv.application import Application, ApplicationPaths

SAMPLE_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document><Placemark><Polygon><outerBoundaryIs><LinearRing>
  <coordinates>
  -122.4790,37.8195,0 -122.4770,37.8195,0 -122.4770,37.8210,0 -122.4790,37.8210,0 -122.4790,37.8195,0
  </coordinates>
  </LinearRing></outerBoundaryIs></Polygon></Placemark></Document>
</kml>"""


def _app(tmp_path: Path) -> Application:
    paths = ApplicationPaths(
        config_path=Path("config/default.yaml"),
        missions_dir=tmp_path / "missions",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )
    app = Application(paths, simulate=True)
    app.initialize()
    return app


def test_mission_workflow_writes_mission_csvs(tmp_path: Path):
    boundary_path = tmp_path / "boundary.kml"
    boundary_path.write_text(SAMPLE_KML)

    app = _app(tmp_path)
    args = SimpleNamespace(
        line_spacing=25.0,
        max_steps=20000,
        dt=0.1,
        out_dir=str(tmp_path / "output"),
    )

    code = main._run_mission_workflow(app, args, str(boundary_path))
    assert code == 0
    assert app.mission is not None

    mission_id = app.mission.id
    csv_dir = tmp_path / "output" / "csv" / mission_id
    assert (csv_dir / "waypoints.csv").exists()
    assert (csv_dir / "telemetry.csv").exists()
    assert (csv_dir / "summary.csv").exists()
    summary = (csv_dir / "summary.csv").read_text(encoding="utf-8")
    assert mission_id in summary
    assert "mission_id" in summary
    assert (tmp_path / "output" / "reports" / f"{mission_id}.json").exists()

    app.shutdown()


class _FakeTkRoot:
    """Records after() callbacks; run() invokes them (fake "main thread")."""

    def __init__(self):
        self.scheduled: list = []

    def after(self, ms: int, callback) -> None:
        self.scheduled.append(callback)


class _FakeMissionGUI:
    """Stand-in for usv.ui.gui.MissionGUI (never opens a window)."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.root = _FakeTkRoot()
        self.closed = False

    def mark_done(self) -> None:
        self.closed = True

    def run(self) -> None:
        for cb in list(self.root.scheduled):
            cb()
        deadline = time.monotonic() + 60.0
        while not self.closed and time.monotonic() < deadline:
            time.sleep(0.05)


def test_gui_path_selects_kml_on_main_thread_then_runs_mission(tmp_path, monkeypatch):
    """The GUI's file dialog must run on the tk main thread, and the mission
    on a background thread — this guards that wiring end to end."""
    boundary_path = tmp_path / "boundary.kml"
    boundary_path.write_text(SAMPLE_KML)

    app = _app(tmp_path)
    args = SimpleNamespace(
        boundary=None,
        kml_dir=str(tmp_path),
        line_spacing=25.0,
        max_steps=20000,
        dt=0.1,
        out_dir=str(tmp_path / "output"),
    )

    monkeypatch.setattr("usv.ui.gui.MissionGUI", _FakeMissionGUI)
    monkeypatch.setattr(
        "usv.ui.gui.pick_kml_file", lambda initialdir: str(boundary_path)
    )

    code = main._run_gui(app, args)
    assert code == 0
    assert app.mission is not None
    assert (tmp_path / "output" / "reports" / f"{app.mission.id}.json").exists()
    app.shutdown()


def test_gui_path_aborts_when_no_kml_chosen(tmp_path, monkeypatch):
    app = _app(tmp_path)
    args = SimpleNamespace(
        boundary=None,
        kml_dir=str(tmp_path),
        line_spacing=25.0,
        max_steps=20000,
        dt=0.1,
        out_dir=str(tmp_path / "output"),
    )

    monkeypatch.setattr("usv.ui.gui.MissionGUI", _FakeMissionGUI)
    monkeypatch.setattr("usv.ui.gui.pick_kml_file", lambda initialdir: None)

    code = main._run_gui(app, args)
    assert code == 1
    app.shutdown()
