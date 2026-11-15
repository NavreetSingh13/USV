"""WiFi HaLow (802.11ah) radio driver for long-range communication.

Supports Morse Micro MM6108, Newracom NRC7292, and other 802.11ah modules
via Linux wireless tools (iw, wpa_supplicant).
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import Any

from usv.hal.interfaces import WiFiHaLowInterface
from usv.logging import StructuredLogger


@dataclass
class HaLowConfig:
    interface: str = "wlan1"
    ssid: str = "usv-halow"
    password: str = "usv-halow-pass"
    country_code: str = "US"
    channel: int = 1
    bandwidth_mhz: int = 1
    mcs_index: int = 0
    tx_power_dbm: int = 20


class _NullLogger:
    """Null logger for when no logger is provided."""

    def info(self, subsystem: str, message: str, **kw: Any) -> None:
        pass

    def warning(self, subsystem: str, message: str, **kw: Any) -> None:
        pass

    def error(self, subsystem: str, message: str, **kw: Any) -> None:
        pass

    def log(self, level: str, subsystem: str, message: str, **kw: Any) -> None:
        pass


class RealWiFiHaLow(WiFiHaLowInterface):
    """Real WiFi HaLow radio using Linux wireless stack."""

    def __init__(self, config: HaLowConfig, logger: StructuredLogger | None = None) -> None:
        self._cfg = config
        self._log = logger or _NullLogger()
        self._connected = False
        self._rssi: int | None = None
        self._ip: str | None = None

    def connect(self, ssid: str, password: str) -> bool:
        """Connect to HaLow network using wpa_supplicant."""
        try:
            # Set country code
            subprocess.run(
                ["iw", "reg", "set", self._cfg.country_code],
                check=True, capture_output=True
            )
            # Configure interface
            subprocess.run(
                ["ip", "link", "set", self._cfg.interface, "up"],
                check=True, capture_output=True
            )
            # Set channel and bandwidth
            subprocess.run(
                ["iw", "dev", self._cfg.interface, "set", "freq",
                 str(902_000 + self._cfg.channel * 1_000)],  # 902-928 MHz US band
                check=True, capture_output=True
            )
            # Set TX power
            subprocess.run(
                ["iw", "dev", self._cfg.interface, "set", "txpower",
                 f"fixed {self._cfg.tx_power_dbm * 100}"],
                check=True, capture_output=True
            )
            # Write wpa_supplicant config
            wpa_conf = f"""
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country={self._cfg.country_code}
network={{
    ssid="{ssid}"
    psk="{password}"
    key_mgmt=WPA-PSK
    proto=RSN
    pairwise=CCMP
    group=CCMP
    scan_ssid=1
}}
"""
            with open(f"/etc/wpa_supplicant/wpa_supplicant-{self._cfg.interface}.conf", "w") as f:
                f.write(wpa_conf)
            # Start wpa_supplicant
            subprocess.run(
                ["wpa_supplicant", "-B", "-i", self._cfg.interface,
                 "-c", f"/etc/wpa_supplicant/wpa_supplicant-{self._cfg.interface}.conf"],
                check=True, capture_output=True
            )
            # Wait for association
            for _ in range(30):
                time.sleep(1)
                if self._check_associated():
                    self._connected = True
                    self._update_rssi()
                    self._update_ip()
                    self._log.info("wifi_halow", "connected", ssid=ssid, rssi=self._rssi, ip=self._ip)
                    return True
            self._log.warning("wifi_halow", "association timeout", ssid=ssid)
            return False
        except subprocess.CalledProcessError as e:
            self._log.error("wifi_halow", "connect failed", error=e.stderr.decode() if e.stderr else str(e))
            return False

    def disconnect(self) -> None:
        try:
            subprocess.run(["wpa_cli", "-i", self._cfg.interface, "disconnect"], check=True)
        except Exception:  # noqa: BLE001 - best-effort disconnect
            pass
        self._connected = False
        self._rssi = None
        self._ip = None

    def is_connected(self) -> bool:
        return self._connected and self._check_associated()

    def get_signal_strength(self) -> int | None:
        self._update_rssi()
        return self._rssi

    def get_channel(self) -> int | None:
        return self._cfg.channel

    def get_data_rate(self) -> float | None:
        # Try to get actual bitrate from iw if connected
        if self._connected:
            try:
                result = subprocess.run(
                    ["iw", "dev", self._cfg.interface, "link"],
                    capture_output=True, text=True, timeout=2, check=False
                )
                for line in result.stdout.split("\n"):
                    if "rx bitrate:" in line:
                        # Parse "rx bitrate: 6.5 MBit/s"
                        rate_str = line.split("rx bitrate:")[1].split("MBit/s")[0].strip()
                        return float(rate_str)
                    if "tx bitrate:" in line:
                        rate_str = line.split("tx bitrate:")[1].split("MBit/s")[0].strip()
                        return float(rate_str)
            except Exception:  # noqa: BLE001 - optional metric; use estimate
                pass
        # Fallback to MCS-based estimate
        mcs_rates = {
            0: 0.3, 1: 0.6, 2: 0.9, 3: 1.2, 4: 1.8,
            5: 2.4, 6: 2.7, 7: 3.0, 8: 3.6, 9: 4.8, 10: 6.0
        }
        base = mcs_rates.get(self._cfg.mcs_index, 0.3)
        return base * self._cfg.bandwidth_mhz

    def is_healthy(self) -> bool:
        # Check if interface exists
        try:
            result = subprocess.run(
                ["ip", "link", "show", self._cfg.interface],
                capture_output=True, text=True, timeout=2, check=False
            )
            if result.returncode != 0:
                return False
        except Exception:  # noqa: BLE001 - missing `ip` means not connected
            return False
        
        # If connected, check RSSI
        if self._connected:
            return self._rssi is not None and self._rssi > -100
        # If not connected, interface existing is enough for "healthy" (radio is operational)
        return True

    def get_interface_ip(self) -> str | None:
        self._update_ip()
        return self._ip

    def start(self) -> None:
        """Start the HaLow interface (called by hardware bundle)."""
        if not self._connected:
            self.connect(self._cfg.ssid, self._cfg.password)

    def stop(self) -> None:
        self.disconnect()

    def close(self) -> None:
        """Alias for stop() for compatibility."""
        self.disconnect()

    def _check_associated(self) -> bool:
        try:
            result = subprocess.run(
                ["wpa_cli", "-i", self._cfg.interface, "status"],
                capture_output=True, text=True, timeout=2, check=False
            )
            return "wpa_state=COMPLETED" in result.stdout
        except Exception:  # noqa: BLE001 - missing `wpa_cli` means not associated
            return False

    def _update_rssi(self) -> None:
        try:
            result = subprocess.run(
                ["iw", "dev", self._cfg.interface, "link"],
                capture_output=True, text=True, timeout=2, check=False
            )
            for line in result.stdout.split("\n"):
                if "signal:" in line:
                    self._rssi = int(line.split("signal:")[1].split("dBm")[0].strip())
                    break
        except Exception:  # noqa: BLE001 - optional metric
            pass

    def _update_ip(self) -> None:
        try:
            result = subprocess.run(
                ["ip", "-4", "addr", "show", self._cfg.interface],
                capture_output=True, text=True, timeout=2, check=False
            )
            for line in result.stdout.split("\n"):
                if "inet " in line:
                    self._ip = line.split("inet ")[1].split("/")[0].strip()
                    break
        except Exception:  # noqa: BLE001 - optional metric
            pass


class SimWiFiHaLow(WiFiHaLowInterface):
    """Simulated WiFi HaLow for testing."""

    def __init__(self, hw: Any = None) -> None:
        self._hw = hw
        self._connected = True
        self._rssi: float = -50.0
        self._rate = 5.0

    def connect(self, ssid: str, password: str) -> bool:
        self._connected = True
        return True

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def get_signal_strength(self) -> int | None:
        if self._connected:
            import random
            self._rssi += random.uniform(-2, 2)
            self._rssi = max(-90, min(-30, self._rssi))
            return int(self._rssi)
        return None

    def get_channel(self) -> int | None:
        return 1

    def get_data_rate(self) -> float | None:
        if self._connected:
            import random
            if self._rssi > -60:
                self._rate = min(10.0, self._rate + random.uniform(-0.5, 0.5))
            else:
                self._rate = max(0.1, self._rate + random.uniform(-1.0, 0.2))
            return round(self._rate, 1)
        return None

    def is_healthy(self) -> bool:
        return self._connected

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass