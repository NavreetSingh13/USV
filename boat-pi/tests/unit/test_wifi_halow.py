"""Unit tests for WiFi HaLow interface and implementation."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
from usv.hal.interfaces import WiFiHaLowInterface
from usv.hal.real.wifi_halow import HaLowConfig, RealWiFiHaLow
from usv.hal.simulated import SimWiFiHaLow


def is_windows() -> bool:
    return os.name == "nt"


class TestWiFiHaLowInterface:
    """Test WiFi HaLow interface contract."""

    def test_interface_has_required_methods(self):
        """Verify WiFiHaLowInterface has all required methods."""
        assert hasattr(WiFiHaLowInterface, "connect")
        assert hasattr(WiFiHaLowInterface, "disconnect")
        assert hasattr(WiFiHaLowInterface, "is_connected")
        assert hasattr(WiFiHaLowInterface, "get_signal_strength")
        assert hasattr(WiFiHaLowInterface, "get_channel")
        assert hasattr(WiFiHaLowInterface, "get_data_rate")
        assert hasattr(WiFiHaLowInterface, "is_healthy")


class TestSimWiFiHaLow:
    """Test simulated WiFi HaLow implementation."""

    def setup_method(self):
        self.halow = SimWiFiHaLow()

    def test_connect_returns_true(self):
        """Connect returns True on success."""
        result = self.halow.connect("test-ssid", "test-pass")
        assert result is True

    def test_is_connected_after_connect(self):
        """is_connected returns True after connect."""
        self.halow.connect("test-ssid", "test-pass")
        assert self.halow.is_connected() is True

    def test_disconnect(self):
        """Disconnect sets connected to False."""
        self.halow.connect("test-ssid", "test-pass")
        self.halow.disconnect()
        assert self.halow.is_connected() is False

    def test_get_signal_strength_when_connected(self):
        """Returns signal strength when connected."""
        self.halow.connect("test-ssid", "test-pass")
        rssi = self.halow.get_signal_strength()
        assert rssi is not None
        assert isinstance(rssi, int)
        assert -90 <= rssi <= -30

    def test_get_signal_strength_when_disconnected(self):
        """Returns None when disconnected."""
        rssi = self.halow.get_signal_strength()
        assert rssi is None

    def test_get_channel(self):
        """Returns channel when connected."""
        self.halow.connect("test-ssid", "test-pass")
        channel = self.halow.get_channel()
        assert channel == 1

    def test_get_data_rate(self):
        """Returns data rate when connected."""
        self.halow.connect("test-ssid", "test-pass")
        rate = self.halow.get_data_rate()
        assert rate is not None
        assert isinstance(rate, float)
        assert rate > 0

    def test_is_healthy(self):
        """Simulated HaLow always healthy."""
        assert self.halow.is_healthy() is True


class TestRealWiFiHaLow:
    """Test real WiFi HaLow driver (mocked subprocess)."""

    def setup_method(self):
        self.config = HaLowConfig(
            interface="wlan1",
            ssid="test-ssid",
            password="test-pass",
            country_code="US",
            channel=1,
        )

    @patch("usv.hal.real.wifi_halow.subprocess.run")
    def test_get_signal_strength_parses_iw_station_dump(self, mock_run):
        """get_signal_strength parses RSSI from iw station dump."""
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="signal: -65 dBm\nrx bitrate: 2.0 MBit/s",
            stderr="",
        )

        halow = RealWiFiHaLow(self.config)
        halow._connected = True

        rssi = halow.get_signal_strength()
        assert rssi == -65

        halow.close()

    @patch("usv.hal.real.wifi_halow.subprocess.run")
    def test_get_data_rate_parses_bitrate(self, mock_run):
        """get_data_rate parses bitrate from iw station dump."""
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="rx bitrate: 6.5 MBit/s\ntx bitrate: 6.5 MBit/s",
            stderr="",
        )

        halow = RealWiFiHaLow(self.config)
        halow._connected = True

        rate = halow.get_data_rate()
        assert rate == 6.5

        halow.close()

    @patch("usv.hal.real.wifi_halow.subprocess.run")
    def test_is_healthy_checks_interface_exists(self, mock_run):
        """is_healthy checks if interface exists."""
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        halow = RealWiFiHaLow(self.config)
        halow._healthy = True

        result = halow.is_healthy()
        assert result is True

        # Test unhealthy when interface missing
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="")
        result = halow.is_healthy()
        assert result is False

        halow.close()


class TestHaLowConfig:
    """Test HaLow configuration."""

    def test_default_config(self):
        """Default config has sensible values."""
        config = HaLowConfig()
        assert config.interface == "wlan1"
        assert config.ssid == "usv-halow"
        assert config.channel == 1
        assert config.bandwidth_mhz == 1
        assert config.tx_power_dbm == 20

    def test_custom_config(self):
        """Custom config accepts all parameters."""
        config = HaLowConfig(
            interface="wlan2",
            ssid="custom-ssid",
            password="custom-pass",
            country_code="EU",
            channel=5,
            bandwidth_mhz=2,
            mcs_index=3,
            tx_power_dbm=17,
        )
        assert config.interface == "wlan2"
        assert config.ssid == "custom-ssid"
        assert config.channel == 5
        assert config.bandwidth_mhz == 2


class TestWiFiHaLowHealthCheck:
    """Test WiFi HaLow health checking."""

    def test_simulated_always_healthy(self):
        halow = SimWiFiHaLow()
        assert halow.is_healthy() is True

    @patch("usv.hal.real.wifi_halow.subprocess.run")
    def test_real_healthy_when_interface_up(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        config = HaLowConfig()
        halow = RealWiFiHaLow(config)
        halow._healthy = True
        assert halow.is_healthy() is True
        halow.close()

    @patch("usv.hal.real.wifi_halow.subprocess.run")
    def test_real_unhealthy_when_interface_down(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1)
        config = HaLowConfig()
        halow = RealWiFiHaLow(config)
        halow._healthy = True
        assert halow.is_healthy() is False
        halow.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])