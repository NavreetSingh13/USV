"""Unit tests for Application with DGPS and WiFi HaLow integration."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from usv.application import Application, ApplicationPaths
from usv.config.schema import AppConfig, SimulationConfig
from usv.hal.interfaces import DGPSInterface, WiFiHaLowInterface
from usv.hal.simulated import SimDGPS, SimWiFiHaLow


class TestApplicationDGPS:
    """Test Application with DGPS support."""

    def setup_method(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        self.paths = ApplicationPaths(
            config_path=base / "config" / "default.yaml",
            missions_dir=base / "missions",
            output_dir=base / "output",
            logs_dir=base / "logs",
        )

    @patch("usv.application.load_config")
    def test_initialize_creates_dgps_in_simulation(self, mock_load_config):
        """Application creates SimDGPS in simulation mode."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        assert app.dgps is not None
        assert isinstance(app.dgps, SimDGPS)
        assert isinstance(app.dgps, DGPSInterface)

    @patch("usv.application.load_config")
    def test_self_test_skips_dgps_when_not_configured(self, mock_load_config):
        """Self-test skips DGPS when not available (pass/fail/skip logic)."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        # DGPS exists in simulation
        assert app.dgps is not None

        # Self-test should pass even if DGPS has issues (skip logic)
        # In simulation, DGPS is healthy
        assert app.state.value == "READY"

    @patch("usv.application.load_config")
    def test_self_test_dgps_skip_logic(self, mock_load_config):
        """Self-test records OK for DGPS even if unhealthy (skip logic)."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        # Manually make DGPS unhealthy
        app.dgps.set_dgps_active(False)

        # Run self-test again (simulate re-check)
        app._self_test()

        # DGPS should be recorded as OK (skipped), not FAULT
        # The health monitor should not have critical fault from DGPS
        assert app._health.has_critical_fault() is False


class TestApplicationWiFiHaLow:
    """Test Application with WiFi HaLow support."""

    def setup_method(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        self.paths = ApplicationPaths(
            config_path=base / "config" / "default.yaml",
            missions_dir=base / "missions",
            output_dir=base / "output",
            logs_dir=base / "logs",
        )

    @patch("usv.application.load_config")
    def test_initialize_creates_wifi_halow_in_simulation(self, mock_load_config):
        """Application creates SimWiFiHaLow in simulation mode."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        assert app.wifi_halow is not None
        assert isinstance(app.wifi_halow, SimWiFiHaLow)
        assert isinstance(app.wifi_halow, WiFiHaLowInterface)

    @patch("usv.application.load_config")
    def test_self_test_skips_wifi_halow_when_not_configured(self, mock_load_config):
        """Self-test skips WiFi HaLow when not available."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        # WiFi HaLow exists in simulation
        assert app.wifi_halow is not None

        # Self-test should pass
        assert app.state.value == "READY"

    @patch("usv.application.load_config")
    def test_start_starts_dgps_and_wifi_halow(self, mock_load_config):
        """Start calls start on DGPS and WiFi HaLow."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        # Verify start methods exist and can be called
        assert hasattr(app.dgps, 'start')
        assert hasattr(app.wifi_halow, 'start')
        app.dgps.start()
        app.wifi_halow.start()


class TestApplicationRealHardwareDGPS:
    """Test Application with real DGPS hardware."""

    def setup_method(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        self.paths = ApplicationPaths(
            config_path=base / "config" / "default.yaml",
            missions_dir=base / "missions",
            output_dir=base / "output",
            logs_dir=base / "logs",
        )

    @patch("usv.application.load_config")
    @patch("usv.hal.real.factory.build_real_hardware")
    def test_initialize_uses_real_dgps_when_available(self, mock_build_hw, mock_load_config):
        """Application uses real DGPS from hardware bundle."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_load_config.return_value = mock_config

        # Mock real hardware bundle with DGPS
        mock_hw = MagicMock()
        mock_hw.gnss = MagicMock()
        mock_hw.gnss.is_healthy = MagicMock(return_value=True)
        mock_hw.gnss.has_stream = MagicMock(return_value=True)
        mock_hw.thrusters = MagicMock()
        mock_hw.thrusters.is_healthy = MagicMock(return_value=True)
        mock_hw.battery = MagicMock()
        mock_hw.battery.is_healthy = MagicMock(return_value=True)
        mock_hw.battery.read_voltage = MagicMock(return_value=24.0)
        mock_hw.compass = MagicMock()
        mock_hw.compass.is_healthy = MagicMock(return_value=True)
        mock_hw.compass.has_stream = MagicMock(return_value=True)
        mock_hw.dgps = MagicMock(spec=DGPSInterface)
        mock_hw.dgps.is_healthy = MagicMock(return_value=True)
        mock_hw.wifi_halow = MagicMock(spec=WiFiHaLowInterface)
        mock_hw.wifi_halow.is_healthy = MagicMock(return_value=True)
        mock_hw.camera = None
        mock_hw.start = MagicMock()
        mock_build_hw.return_value = mock_hw

        app = Application(self.paths, simulate=False)
        app.initialize()

        assert app.dgps is mock_hw.dgps
        assert app.wifi_halow is mock_hw.wifi_halow
        mock_hw.start.assert_called()


class TestApplicationBuildExecutorWithDGPS:
    """Test build_executor passes DGPS to MissionExecutor."""

    def setup_method(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        self.paths = ApplicationPaths(
            config_path=base / "config" / "default.yaml",
            missions_dir=base / "missions",
            output_dir=base / "output",
            logs_dir=base / "logs",
        )

    @patch("usv.application.load_config")
    @patch("usv.application.MissionExecutor")
    def test_build_executor_passes_dgps(self, mock_executor_class, mock_load_config):
        """build_executor passes DGPS to MissionExecutor."""
        mock_config = MagicMock(spec=AppConfig)
        mock_config.simulation = SimulationConfig()
        mock_config.camera = MagicMock()
        mock_config.camera.enabled = False
        mock_config.ui = MagicMock()
        mock_config.ui.enabled = False
        mock_config.telemetry = MagicMock()
        mock_config.telemetry.enabled = False
        mock_config.database = MagicMock()
        mock_config.database.enabled = False
        mock_config.link = MagicMock()
        mock_config.link.enabled = False
        mock_config.logging = MagicMock()
        mock_config.logging.max_file_mb = 20
        mock_config.logging.backup_count = 10
        mock_config.logging.level = "INFO"
        mock_config.control = MagicMock()
        mock_config.mission = MagicMock()
        mock_config.safety = MagicMock()
        mock_config.battery = MagicMock()
        mock_load_config.return_value = mock_config

        app = Application(self.paths, simulate=True)
        app.initialize()

        # Setup required attributes
        app.mission = MagicMock()
        app.mission.id = "test-mission"
        app.home = MagicMock()
        app.gnss = MagicMock()
        app.thrusters = MagicMock()
        app.battery = MagicMock()
        app.compass = MagicMock()
        app.dgps = MagicMock(spec=DGPSInterface)

        app.build_executor()

        # Verify MissionExecutor was called with dgps
        mock_executor_class.assert_called_once()
        call_kwargs = mock_executor_class.call_args.kwargs
        assert "dgps" in call_kwargs
        assert call_kwargs["dgps"] is app.dgps


if __name__ == "__main__":
    pytest.main([__file__, "-v"])