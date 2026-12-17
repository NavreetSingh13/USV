"""Console-side telemetry contract and planned-track download tests.

These exercise the boundary between the two Pis: the flat telemetry keys the
boat publishes, the legacy keys an older boat may still send, and the KML the
console fetches after a mission is planned. Getting any of this wrong is
silent — the operator sees dashes or an empty map and only finds out at the
water.
"""

from __future__ import annotations

import hashlib
import socket
import threading
import time

import pytest
from fakes import make_app
from gs.mission import MissionStore, extract_plan_geometry

PLAN_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <name>Survey Boundary</name>
      <Polygon><outerBoundaryIs><LinearRing><coordinates>
        1.0000,2.0000,0 1.0010,2.0000,0 1.0010,2.0010,0 1.0000,2.0000,0
      </coordinates></LinearRing></outerBoundaryIs></Polygon>
    </Placemark>
    <Placemark>
      <name>Planned Survey Track</name>
      <LineString><coordinates>
        2.0000,1.0000,0 2.0005,1.0000,0 2.0005,1.0005,0
      </coordinates></LineString>
    </Placemark>
    <Placemark><name>WP0</name><Point><coordinates>2.0000,1.0000,0</coordinates></Point></Placemark>
    <Placemark><name>WP1</name><Point><coordinates>2.0005,1.0000,0</coordinates></Point></Placemark>
  </Document>
</kml>
"""


def _app(gs_config, events, clock):
    return make_app(gs_config, events, clock)


def test_canonical_telemetry_is_parsed(gs_config, events, clock):
    app = _app(gs_config, events, clock)
    app._handle_telemetry(
        {
            "schema": 1,
            "state": "RUNNING",
            "armed": True,
            "mission_id": "m-1",
            "mission_state": "RUNNING",
            "waypoint_index": 4,
            "waypoint_total": 20,
            "lat": 51.5,
            "lon": -0.12,
            "heading_deg": 95.0,
            "speed_mps": 1.1,
            "cte_m": -0.8,
            "thruster_left_pct": 42.0,
            "thruster_right_pct": 38.0,
            "battery_v": 24.6,
            "comms": {"link_state": "CONNECTED"},
        }
    )
    snap = app.snapshot
    assert snap.schema == 1
    assert snap.state == "RUNNING"
    assert snap.armed is True
    assert snap.mission_id == "m-1"
    assert snap.waypoint_index == 4
    assert snap.waypoint_total == 20
    assert snap.lat == pytest.approx(51.5)
    assert snap.lon == pytest.approx(-0.12)
    assert snap.cte_m == pytest.approx(-0.8)
    assert snap.thruster_left_pct == pytest.approx(42.0)
    assert snap.battery_v == pytest.approx(24.6)
    assert snap.link_state == "CONNECTED"
    assert snap.progress_pct == pytest.approx(20.0)


def test_legacy_display_state_keys_still_work(gs_config, events, clock):
    """A console updated ahead of the boat must not show a wall of dashes."""
    app = _app(gs_config, events, clock)
    app._handle_telemetry(
        {
            "app_state": "ARMED",
            "mission_state": "ARMED",
            "current_waypoint": 2,
            "total_waypoints": 8,
            "latitude": 52.25,
            "longitude": 4.5,
            "battery_voltage": 25.1,
            "left_thrust_pct": 10.0,
            "right_thrust_pct": 12.0,
            "mission": {"loaded": True, "id": "legacy-7", "waypoints": 8},
            "comms": {"state": "CONNECTED"},
        }
    )
    snap = app.snapshot
    assert snap.state == "ARMED"
    assert snap.armed is True
    assert snap.mission_id == "legacy-7"
    assert snap.waypoint_index == 2
    assert snap.waypoint_total == 8
    assert snap.lat == pytest.approx(52.25)
    assert snap.lon == pytest.approx(4.5)
    assert snap.battery_v == pytest.approx(25.1)
    assert snap.thruster_left_pct == pytest.approx(10.0)
    assert snap.thruster_right_pct == pytest.approx(12.0)
    assert snap.link_state == "CONNECTED"


def test_zero_zero_is_not_a_fix(gs_config, events, clock):
    app = _app(gs_config, events, clock)
    app._handle_telemetry({"state": "READY", "lat": 0.0, "lon": 0.0})
    assert app.snapshot.lat is None
    assert app.snapshot.lon is None
    assert app.snapshot.has_fix is False
    assert not any("Position" == label for label, _ in app.snapshot.rows())


def test_planned_kml_is_split_into_boundary_track_and_waypoints():
    boundary, track, waypoints = extract_plan_geometry(PLAN_KML)
    assert boundary == [(2.0, 1.0), (2.0, 1.001), (2.001, 1.001), (2.0, 1.0)]
    assert track == [(1.0, 2.0), (1.0, 2.0005), (1.0005, 2.0005)]
    assert waypoints == [(1.0, 2.0), (1.0, 2.0005)]


def test_downloaded_plan_is_shown_on_the_map(gs_config, events, clock, tmp_path):
    app = _app(gs_config, events, clock)
    path = tmp_path / "plan_m-1.kml"
    path.write_text(PLAN_KML, encoding="utf-8")
    app._handle_planned_kml(path)
    view = app.view_state()
    assert len(view.boundary) == 4
    assert len(view.planned) == 3
    assert len(view.waypoints) == 2
    assert app._plan_loaded_for is None  # no mission id had been requested


def test_plan_is_requested_once_per_mission(gs_config, events, clock, monkeypatch):
    app = _app(gs_config, events, clock)
    requested: list[str] = []
    monkeypatch.setattr(
        app.missions,
        "download",
        lambda name, cb=None: requested.append(name) or True,
    )
    app._maybe_fetch_plan("mission-a")
    app._maybe_fetch_plan("mission-a")
    assert requested == ["plan_mission-a.kml"]
    app._plan_loaded_for = "mission-a"
    app._maybe_fetch_plan("mission-a")
    assert requested == ["plan_mission-a.kml"]
    app._maybe_fetch_plan("mission-b")
    assert requested == ["plan_mission-a.kml", "plan_mission-b.kml"]


class _OneShotGetServer(threading.Thread):
    """A tiny TCP server that answers one GET with the KML bytes."""

    def __init__(self, port: int, payload: bytes):
        super().__init__(daemon=True)
        self.payload = payload
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(1)
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            conn, _ = self.sock.accept()
            with conn:
                conn.recv(4096)
                response = (
                    f"DATA plan_m-1.kml {len(self.payload)} "
                    f"{hashlib.sha256(self.payload).hexdigest()}\n"
                ).encode()
                conn.sendall(response)
                conn.sendall(self.payload)
        except Exception as exc:  # noqa: BLE001
            self.error = exc
        finally:
            self.sock.close()


def test_mission_store_downloads_and_verifies(gs_config, events, clock, tmp_path):
    payload = PLAN_KML.encode("utf-8")
    server = _OneShotGetServer(gs_config.file_port, payload)
    server.start()

    store = MissionStore(gs_config, events, now_fn=clock.now)
    loaded: list = []
    assert store.download("plan_m-1.kml", lambda p: loaded.append(p)) is True
    server.join(timeout=5)
    for _ in range(100):
        if loaded:
            break
        time.sleep(0.05)

    assert server.error is None
    assert loaded, "the download callback never ran"
    downloaded = loaded[0]
    assert downloaded.read_bytes() == payload
    assert not list(tmp_path.glob("missions/.plan_*.part"))
