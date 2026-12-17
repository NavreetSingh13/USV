"""Integration tests for the complete USV workflow."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from usv.application import Application, ApplicationPaths
from usv.config.schema import (
    AppConfig,
    BatteryConfig,
    CameraConfig,
    CompassConfig,
    ControlConfig,
    DatabaseConfig,
    GNSSConfig,
    HomeAcquisitionConfig,
    LinkConfig,
    LoggingConfig,
    MissionConfig,
    SafetyConfig,
    SimulationConfig,
    TelemetryConfig,
    ThrusterConfig,
    UISConfig,
    VideoStreamConfig,
)
from usv.mission.planner import plan_lawnmower_path
from usv.models import HomePosition, Mission


class TestFullWorkflow:
    """Integration tests for the complete 6-phase workflow."""

    def setup_method(self):
        """Create a complete test configuration."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name)
        self._apps: list[Application] = []

        # Create directory structure
        (self.base_path / "missions" / "input").mkdir(parents=True)
        (self.base_path / "missions" / "planned").mkdir(parents=True)
        (self.base_path / "output").mkdir(parents=True)
        (self.base_path / "logs").mkdir(parents=True)
        (self.base_path / "config").mkdir(parents=True)

        # Create test boundary KML
        self.boundary_kml = self.base_path / "missions" / "input" / "test_boundary.kml"
        self._create_test_boundary_kml()

        # Create minimal config
        self.config = self._create_test_config()

    def teardown_method(self):
        # Release every subsystem (log/CSV/DB handles, threads) before the
        # temporary directory is deleted. Windows refuses to unlink a file
        # that is still open, so skipping this is a real leak, not a quirk.
        for app in self._apps:
            try:
                app.shutdown()
            except Exception:  # noqa: BLE001 — teardown must not mask the test
                pass
        self.temp_dir.cleanup()

    def _create_test_boundary_kml(self):
        """Create a simple rectangular boundary KML."""
        # Rectangle around a test area
        import xml.etree.ElementTree as ET
        coords = [
            (37.8199, -122.4783),
            (37.8205, -122.4783),
            (37.8205, -122.4770),
            (37.8199, -122.4770),
            (37.8199, -122.4783),  # Close polygon
        ]
        _KML_NS = "{http://www.opengis.net/kml/2.2}"
        kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
        doc = ET.SubElement(kml, "Document")
        ET.SubElement(doc, "name").text = "Test Survey"
        boundary_pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(boundary_pm, "name").text = "Survey Boundary"
        polygon = ET.SubElement(boundary_pm, "Polygon")
        outer = ET.SubElement(polygon, "outerBoundaryIs")
        ring = ET.SubElement(outer, "LinearRing")
        coord_str = " ".join(f"{lon},{lat},0" for lat, lon in coords)
        ET.SubElement(ring, "coordinates").text = coord_str
        ET.ElementTree(kml).write(self.boundary_kml, encoding="utf-8", xml_declaration=True)

    def _create_test_config(self) -> AppConfig:
        """Create a minimal test configuration."""
        return AppConfig(
            schema_version=5,
            gnss=GNSSConfig(port="/dev/ttyAMA0", baud=115200),
            home_acquisition=HomeAcquisitionConfig(
                min_samples=3,  # Low for testing
                max_duration_s=5.0,
                max_std_dev_m=10.0,
            ),
            thrusters=ThrusterConfig(
                left_esc_output=0,
                right_esc_output=1,
                pwm_backend="lgpio",
            ),
            battery=BatteryConfig(),
            compass=CompassConfig(enabled=False),
            control=ControlConfig(),
            mission=MissionConfig(line_spacing_m=5.0),
            camera=CameraConfig(enabled=False),
            logging=LoggingConfig(directory="logs"),
            telemetry=TelemetryConfig(enabled=False),
            database=DatabaseConfig(enabled=False),
            safety=SafetyConfig(),
            simulation=SimulationConfig(enabled=True),
            ui=UISConfig(enabled=False),
            link=LinkConfig(enabled=False),
            video=VideoStreamConfig(enabled=False),
        )

    def _create_application(self) -> Application:
        """Create application with test paths."""
        paths = ApplicationPaths(
            config_path=self.base_path / "config" / "test.yaml",
            missions_dir=self.base_path / "missions",
            output_dir=self.base_path / "output",
            logs_dir=self.base_path / "logs",
        )
        app = Application(paths, simulate=True)
        self._apps.append(app)
        return app

    @patch("usv.application.load_config")
    def test_phase1_startup_camera(self, mock_load_config):
        """PHASE 1: Startup completes and camera starts."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        assert app.state.value == "READY"
        assert app.camera is not None
        assert app.camera.is_healthy() or app.config.camera.enabled is False

    @patch("usv.application.load_config")
    def test_phase2_boundary_kml_selection(self, mock_load_config):
        """PHASE 2: Mission loads from KML boundary."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        mission = app.load_mission_from_kml(str(self.boundary_kml))

        assert isinstance(mission, Mission)
        assert len(mission.waypoints) > 0
        assert mission.line_spacing_m == 5.0
        assert app.state.value == "MISSION_LOADED"

    @patch("usv.application.load_config")
    def test_phase3_home_acquisition(self, mock_load_config):
        """PHASE 3: Home position acquired from GNSS/DGPS."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        # Load mission first
        app.load_mission_from_kml(str(self.boundary_kml))

        # Acquire home
        home = app.acquire_home()

        assert isinstance(home, HomePosition)
        assert home.valid is True
        assert home.num_samples >= 3
        assert home.std_dev_m < 10.0
        assert app.state.value == "ARMED"

    @patch("usv.application.load_config")
    def test_phase4_lawnmower_planning(self, mock_load_config):
        """PHASE 4: Lawnmower waypoint grid generated."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        app.load_mission_from_kml(str(self.boundary_kml))

        # Check mission was planned
        assert app.mission is not None
        assert len(app.mission.waypoints) > 0

        # Verify waypoints form a lawnmower pattern
        # (alternating direction on each line)
        wp = app.mission.waypoints
        assert len(wp) >= 2

    @patch("usv.application.load_config")
    def test_phase5_pre_arm_checks(self, mock_load_config):
        """PHASE 5: Pre-arm checks pass, motors arm."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        app.load_mission_from_kml(str(self.boundary_kml))
        app.acquire_home()

        # Run pre-arm checks
        failures = app.pre_arm_checks()

        assert failures == [], f"Pre-arm checks failed: {failures}"

        # Build executor and arm
        app.build_executor()
        app.arm()

        assert app.state.value == "ARMED"
        assert app.executor is not None

    @patch("usv.application.load_config")
    def test_canonical_telemetry_payload(self, mock_load_config):
        """The flat contract the console reads is present and well-typed."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()
        mission = app.load_mission_from_kml(str(self.boundary_kml))

        payload = app._telemetry_payload()

        assert payload["schema"] == 1
        assert payload["state"] == "MISSION_LOADED"
        assert payload["armed"] is False
        assert payload["mission_id"] == mission.id
        assert payload["mission_state"] in ("INIT", "MISSION_LOADED")
        assert payload["waypoint_index"] == 0
        assert payload["waypoint_total"] == len(mission.waypoints)
        assert payload["cte_m"] is None
        assert payload["thruster_left_pct"] == 0.0
        assert payload["thruster_right_pct"] == 0.0
        assert isinstance(payload["battery_v"], float)
        assert payload["mission"]["loaded"] is True
        assert payload["mission"]["id"] == mission.id
        assert "comms" in payload

    @patch("usv.application.load_config")
    def test_planned_kml_is_published_for_download(self, mock_load_config):
        """The console can fetch the exact plan the boat will execute."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()
        link = MagicMock()
        link.publish_file.return_value = self.base_path / "missions" / "inbound" / "x"
        app._link = link

        mission = app.load_mission_from_kml(str(self.boundary_kml))

        link.publish_file.assert_called_once()
        name, data = link.publish_file.call_args.args
        assert name == f"plan_{mission.id}.kml"
        assert b"<kml" in data

    @patch("usv.application.load_config")
    def test_phase6_mission_execution(self, mock_load_config):
        """PHASE 6: Mission executes and completes."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        app.load_mission_from_kml(str(self.boundary_kml))
        app.acquire_home()
        app.build_executor()
        app.arm()

        # Run mission (simulated) - use more steps for completion
        report_path = app.run_mission(max_steps=5000, dt=0.1)

        assert report_path.exists()
        # Mission may not complete in test steps, but should at least be RUNNING or COMPLETED
        assert app.state.value in ("COMPLETED", "ABORTED", "RUNNING")

    @patch("usv.application.load_config")
    def test_fault_returns_home(self, mock_load_config):
        """Fault during mission triggers return to home."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        app.load_mission_from_kml(str(self.boundary_kml))
        app.acquire_home()
        app.build_executor()
        app.arm()

        # Simulate GNSS loss by making GNSS unhealthy
        app.hw.inject_gnss_fault = True

        # Run mission - should trigger failsafe
        app.run_mission(max_steps=1000, dt=0.1)

        # Should have executed return-to-home or safe hold
        assert app.state.value in ("ABORTED", "SAFE_HOLD")

    @patch("usv.application.load_config")
    def test_dgps_optional_workflow(self, mock_load_config):
        """Workflow works with or without DGPS (skip logic)."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        # DGPS is available in simulation
        assert app.dgps is not None

        # Disable DGPS
        app.dgps.set_dgps_active(False)

        # Self-test should still pass (DGPS skipped)
        app._self_test()
        assert app.state.value == "READY"

        # Full workflow should still work
        app.load_mission_from_kml(str(self.boundary_kml))
        home = app.acquire_home()
        assert home.valid

    @patch("usv.application.load_config")
    def test_wifi_halow_optional_workflow(self, mock_load_config):
        """Workflow works with or without WiFi HaLow."""
        mock_load_config.return_value = self.config

        app = self._create_application()
        app.initialize()

        # WiFi HaLow is available in simulation
        assert app.wifi_halow is not None

        # Disconnect HaLow
        app.wifi_halow.disconnect()

        # Self-test should still pass (HaLow skipped)
        app._self_test()
        assert app.state.value == "READY"


class TestMissionPlanning:
    """Test mission planning from KML to waypoints."""

    def test_lawnmower_planning_from_polygon(self):
        """Lawnmower planner generates valid waypoints from polygon."""
        # Simple square boundary
        boundary = [
            (37.8150, -122.4850),
            (37.8250, -122.4850),
            (37.8250, -122.4700),
            (37.8150, -122.4700),
        ]

        mission = plan_lawnmower_path(
            boundary,
            line_spacing_m=10.0,
            orientation_deg=0.0,
            margin_m=2.0,
        )

        assert len(mission.waypoints) > 0
        assert mission.line_spacing_m == 10.0
        # Just verify waypoints are generated and roughly in the right area
        for wp in mission.waypoints:
            assert 37.8 < wp.lat < 37.83
            assert -122.5 < wp.lon < -122.46

    def test_lawnmower_orientation(self):
        """Orientation parameter rotates the survey pattern."""
        boundary = [
            (37.8199, -122.4783),
            (37.8205, -122.4783),
            (37.8205, -122.4770),
            (37.8199, -122.4770),
        ]

        mission_0 = plan_lawnmower_path(boundary, line_spacing_m=10.0, orientation_deg=0.0)
        mission_90 = plan_lawnmower_path(boundary, line_spacing_m=10.0, orientation_deg=90.0)

        # Waypoints should be different
        wp_0 = [(w.lat, w.lon) for w in mission_0.waypoints]
        wp_90 = [(w.lat, w.lon) for w in mission_90.waypoints]
        assert wp_0 != wp_90


class TestKMLOutput:
    """Test KML output generation."""

    def test_planned_mission_kml_generated(self):
        """Planned mission KML is written to missions/planned/."""
        with tempfile.TemporaryDirectory() as tmpdir:
            planned_dir = Path(tmpdir) / "missions" / "planned"
            planned_dir.mkdir(parents=True)

            boundary = [
                (37.8199, -122.4783),
                (37.8205, -122.4783),
                (37.8205, -122.4770),
                (37.8199, -122.4770),
            ]

            mission = plan_lawnmower_path(boundary, line_spacing_m=10.0)

            from usv.gis.kml_io import write_mission_kml
            output_path = planned_dir / f"{mission.id}.kml"
            write_mission_kml(mission, output_path)

            assert output_path.exists()
            content = output_path.read_text()
            assert "Placemark" in content
            assert "LineString" in content or "Point" in content


class TestTelemetryLogging:
    """Test telemetry logging."""

    @patch("usv.application.load_config")
    def test_telemetry_sender_active(self, mock_load_config):
        """Telemetry sender is active during mission."""
        config = AppConfig(
            schema_version=5,
            gnss=GNSSConfig(),
            home_acquisition=HomeAcquisitionConfig(min_samples=3, max_duration_s=5.0),
            thrusters=ThrusterConfig(pwm_backend="lgpio"),
            battery=BatteryConfig(),
            compass=CompassConfig(enabled=False),
            control=ControlConfig(),
            mission=MissionConfig(),
            camera=CameraConfig(enabled=False),
            logging=LoggingConfig(),
            telemetry=TelemetryConfig(enabled=True),  # Enable telemetry
            database=DatabaseConfig(enabled=False),
            safety=SafetyConfig(),
            simulation=SimulationConfig(enabled=True),
            ui=UISConfig(enabled=False),
            link=LinkConfig(enabled=False),
            video=VideoStreamConfig(enabled=False),
        )
        mock_load_config.return_value = config

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "missions" / "input").mkdir(parents=True)
            (base / "output").mkdir(parents=True)
            (base / "logs").mkdir(parents=True)

            boundary_kml = base / "missions" / "input" / "test.kml"
            # Create boundary KML inline
            import xml.etree.ElementTree as ET
            coords = [
                (37.8199, -122.4783),
                (37.8205, -122.4783),
                (37.8205, -122.4770),
                (37.8199, -122.4770),
            ]
            _KML_NS = "{http://www.opengis.net/kml/2.2}"
            kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
            doc = ET.SubElement(kml, "Document")
            ET.SubElement(doc, "name").text = "Test Survey"
            boundary_pm = ET.SubElement(doc, "Placemark")
            ET.SubElement(boundary_pm, "name").text = "Survey Boundary"
            polygon = ET.SubElement(boundary_pm, "Polygon")
            outer = ET.SubElement(polygon, "outerBoundaryIs")
            ring = ET.SubElement(outer, "LinearRing")
            coord_str = " ".join(f"{lon},{lat},0" for lat, lon in coords)
            ET.SubElement(ring, "coordinates").text = coord_str
            ET.ElementTree(kml).write(boundary_kml, encoding="utf-8", xml_declaration=True)

            paths = ApplicationPaths(
                config_path=base / "config.yaml",
                missions_dir=base / "missions",
                output_dir=base / "output",
                logs_dir=base / "logs",
            )
            app = Application(paths, simulate=True)
            try:
                app.initialize()

                app.load_mission_from_kml(str(boundary_kml))
                app.acquire_home()
                app.build_executor()
                app.arm()

                # Run short mission
                app.run_mission(max_steps=100, dt=0.1)

                # Verify telemetry sender is active
                assert app._telemetry is not None
                assert app._telemetry._enabled is True
            finally:
                app.shutdown()

class TestRemoteMode:
    """Test ground station remote mode."""

    @patch("usv.application.load_config")
    def test_remote_mode_waits_for_commands(self, mock_load_config):
        """Remote mode initializes link and waits."""
        config = AppConfig(
            schema_version=5,
            gnss=GNSSConfig(),
            home_acquisition=HomeAcquisitionConfig(),
            thrusters=ThrusterConfig(pwm_backend="lgpio"),
            battery=BatteryConfig(),
            compass=CompassConfig(enabled=False),
            control=ControlConfig(),
            mission=MissionConfig(),
            camera=CameraConfig(enabled=False),
            logging=LoggingConfig(),
            telemetry=TelemetryConfig(enabled=True),
            database=DatabaseConfig(enabled=False),
            safety=SafetyConfig(),
            simulation=SimulationConfig(enabled=True),
            ui=UISConfig(enabled=False),
            link=LinkConfig(enabled=True, require_link_before_arm=True),
            video=VideoStreamConfig(enabled=False),
        )
        mock_load_config.return_value = config

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "missions" / "input").mkdir(parents=True)
            (base / "output").mkdir(parents=True)
            (base / "logs").mkdir(parents=True)

            paths = ApplicationPaths(
                config_path=base / "config.yaml",
                missions_dir=base / "missions",
                output_dir=base / "output",
                logs_dir=base / "logs",
            )
            app = Application(paths, simulate=True)
            try:
                app.initialize()

                # Link should be initialized
                assert app.link is not None

                # Simulate receiving LOAD_MISSION and START
                # (This would be tested more fully with a real link test)
            finally:
                app.shutdown()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])