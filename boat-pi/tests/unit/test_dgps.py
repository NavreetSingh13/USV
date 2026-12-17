"""Unit tests for DGPS interface and implementation."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from usv.hal.interfaces import DGPSInterface
from usv.hal.real.dgps import RealDGPS
from usv.hal.simulated import SimDGPS, SimulatedHardware


class TestDGPSInterface:
    """Test DGPS interface contract."""

    def test_interface_has_required_methods(self):
        """Verify DGPSInterface extends GNSSInterface with DGPS methods."""
        assert hasattr(DGPSInterface, "get_correction_age")
        assert hasattr(DGPSInterface, "get_station_id")
        assert hasattr(DGPSInterface, "is_dgps_active")
        # Inherited from GNSSInterface
        assert hasattr(DGPSInterface, "read")
        assert hasattr(DGPSInterface, "is_healthy")
        assert hasattr(DGPSInterface, "has_stream")


class TestSimDGPS:
    """Test simulated DGPS implementation."""

    def setup_method(self):
        self.hw = SimulatedHardware(seed=42)
        self.dgps = SimDGPS(self.hw)

    def test_read_returns_dgps_fix(self):
        """Simulated DGPS returns fix with DGPS quality (2)."""
        fix = self.dgps.read()
        assert fix is not None
        assert fix.fix_quality == 2  # DGPS fix quality

    def test_dgps_has_better_hdop(self):
        """DGPS should have better HDOP than standard GNSS."""
        fix = self.dgps.read()
        assert fix.hdop < 1.0  # Better than standard GNSS

    def test_dgps_has_more_satellites(self):
        """DGPS should report more satellites."""
        fix = self.dgps.read()
        assert fix.num_sats >= 10

    def test_is_healthy_when_active(self):
        """DGPS healthy when active."""
        assert self.dgps.is_healthy() is True

    def test_is_dgps_active(self):
        """DGPS reports active when enabled."""
        assert self.dgps.is_dgps_active() is True

    def test_get_correction_age(self):
        """Returns correction age."""
        age = self.dgps.get_correction_age()
        assert age is not None
        assert isinstance(age, float)
        assert age > 0

    def test_get_station_id(self):
        """Returns station ID."""
        station_id = self.dgps.get_station_id()
        assert station_id is not None
        assert isinstance(station_id, int)

    def test_set_dgps_inactive(self):
        """Can disable DGPS mode."""
        self.dgps.set_dgps_active(False)
        assert self.dgps.is_dgps_active() is False
        assert self.dgps.is_healthy() is False


class TestRealDGPS:
    """Test real DGPS driver (mocked serial)."""

    @patch("usv.hal.real.dgps.serial.Serial")
    def test_start_opens_serial_ports(self, mock_serial):
        """Start opens both NMEA and RTCM ports."""
        mock_serial_instance = MagicMock()
        mock_serial_instance.in_waiting = 0
        mock_serial.return_value = mock_serial_instance

        dgps = RealDGPS(
            port="/dev/ttyAMA0",
            baud=115200,
            rtcm_port="/dev/ttyAMA1",
            rtcm_baud=115200,
        )
        dgps.start()

        assert mock_serial.call_count == 2
        dgps.close()

    @patch("usv.hal.real.dgps.serial.Serial")
    def test_parse_gga_dgps_fix(self, mock_serial):
        """Parse GGA sentence with DGPS fix quality."""
        mock_serial_instance = MagicMock()
        mock_serial_instance.in_waiting = 0
        mock_serial.return_value = mock_serial_instance

        dgps = RealDGPS(port="/dev/ttyAMA0", baud=115200)
        dgps.start()

        # Inject a DGPS GGA sentence via handle_sentence (what the reader thread calls)
        from usv.hal.nmea import ParsedSentence
        gga = "$GPGGA,123519,4807.038,N,01131.000,E,2,08,0.9,545.4,M,46.9,M,1.2,1234*47"
        parts = gga.split(",")
        # Remove $GP from talker and GGA from type
        parsed = ParsedSentence(
            talker="GP",
            sentence_type="GGA",
            data=tuple(parts[1:]),
        )
        dgps.handle_sentence(parsed)

        fix = dgps.read()
        assert fix is not None
        assert fix.fix_quality == 2  # DGPS
        assert fix.lat == pytest.approx(48.1173, rel=1e-3)
        assert fix.lon == pytest.approx(11.51667, rel=1e-3)
        assert fix.num_sats == 8
        assert fix.hdop == 0.9
        assert dgps.is_dgps_active() is True
        assert dgps.get_station_id() == 1234
        assert dgps.get_correction_age() == 1.2

        dgps.close()

    @patch("usv.hal.real.dgps.serial.Serial")
    def test_parse_gga_gps_fix(self, mock_serial):
        """Parse GGA sentence with standard GPS fix quality."""
        mock_serial_instance = MagicMock()
        mock_serial_instance.in_waiting = 0
        mock_serial.return_value = mock_serial_instance

        dgps = RealDGPS(port="/dev/ttyAMA0", baud=115200)
        dgps.start()

        # Inject a standard GPS GGA sentence (fix quality = 1)
        from usv.hal.nmea import ParsedSentence
        gga = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
        parts = gga.split(",")
        parsed = ParsedSentence(
            talker="GP",
            sentence_type="GGA",
            data=tuple(parts[1:]),
        )
        dgps.handle_sentence(parsed)

        assert dgps.is_dgps_active() is False
        assert dgps.get_station_id() is None

        dgps.close()

    @patch("usv.hal.real.dgps.serial.Serial")
    def test_read_returns_none_when_stale(self, mock_serial):
        """Read returns None when fix is older than max_fix_age."""
        mock_serial_instance = MagicMock()
        mock_serial_instance.in_waiting = 0
        mock_serial.return_value = mock_serial_instance

        dgps = RealDGPS(port="/dev/ttyAMA0", baud=115200, max_fix_age_s=1.0)
        dgps.start()

        # No data received yet
        fix = dgps.read()
        assert fix is None

        dgps.close()

    @patch("usv.hal.real.dgps.serial.Serial")
    def test_has_stream_when_receiving(self, mock_serial):
        """has_stream returns True when NMEA sentences received."""
        mock_serial_instance = MagicMock()
        mock_serial_instance.in_waiting = 0
        mock_serial.return_value = mock_serial_instance

        dgps = RealDGPS(port="/dev/ttyAMA0", baud=115200)
        dgps.start()

        assert dgps.has_stream() is False  # No data yet

        # Simulate receiving data by calling handle_sentence
        from usv.hal.nmea import ParsedSentence
        gga = "$GPGGA,123519,4807.038,N,01131.000,E,2,08,0.9,545.4,M,46.9,M,1.2,1234*47"
        parts = gga.split(",")
        parsed = ParsedSentence(
            talker="GP",
            sentence_type="GGA",
            data=tuple(parts[1:]),
        )
        dgps.handle_sentence(parsed)

        assert dgps.has_stream() is True

        dgps.close()


class TestDGPSHealthCheck:
    """Test DGPS health checking logic."""

    def test_simulated_dgps_healthy(self):
        hw = SimulatedHardware(seed=42)
        dgps = SimDGPS(hw)
        assert dgps.is_healthy() is True

    def test_simulated_dgps_unhealthy_when_disabled(self):
        hw = SimulatedHardware(seed=42)
        dgps = SimDGPS(hw)
        dgps.set_dgps_active(False)
        assert dgps.is_healthy() is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])