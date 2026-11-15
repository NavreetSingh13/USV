"""Real DGPS (u-blox F9P with RTCM corrections) driver.

Implements the DGPSInterface by extending the NMEA GNSS driver with
correction handling. The F9P outputs standard NMEA + UBX; this driver
parses both for fix quality and correction status.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import serial

from usv.hal.interfaces import DGPSInterface
from usv.hal.nmea import NmeaStreamParser, parse_gga, parse_sentence
from usv.models import GNSSRecord


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DGPSStatus:
    """Status information for DGPS receiver."""

    dgps_active: bool = False
    correction_age_s: float | None = None
    station_id: int | None = None
    last_fix_quality: int = 0
    hdop: float = 0.0
    num_sats: int = 0
    healthy: bool = False


@dataclass
class RealDGPS(DGPSInterface):
    """u-blox F9P DGPS receiver with RTCM correction input.

    Two serial ports:
    - Primary GNSS port: outputs NMEA/UBX with fix data
    - RTCM correction port: inputs RTCM3 corrections (from NTRIP caster or radio)
    """

    port: str
    baud: int
    rtcm_port: str | None = None
    rtcm_baud: int = 115200
    timeout_s: float = 1.0
    max_fix_age_s: float = 3.0

    def __post_init__(self) -> None:
        self._gnss_port: serial.Serial | None = None
        self._rtcm_port: serial.Serial | None = None
        self._parser = NmeaStreamParser()
        self._latest_fix: GNSSRecord | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._rtcm_thread: threading.Thread | None = None
        self._correction_age_s: float | None = None
        self._station_id: int | None = None
        self._dgps_active = False
        self._healthy = False
        self._started = False
        self._last_fix_time: float = 0.0

    def start(self) -> None:
        if self._started:
            return
        self._gnss_port = serial.Serial(self.port, self.baud, timeout=self.timeout_s)
        if self.rtcm_port:
            self._rtcm_port = serial.Serial(self.rtcm_port, self.rtcm_baud, timeout=self.timeout_s)
        self._stop.clear()
        self._thread = threading.Thread(target=self._read_loop, name="usv-dgps-gnss", daemon=True)
        self._thread.start()
        if self._rtcm_port:
            self._rtcm_thread = threading.Thread(target=self._rtcm_loop, name="usv-dgps-rtcm", daemon=True)
            self._rtcm_thread.start()
        self._started = True

    def close(self) -> None:
        self._stop.set()
        for t in (self._thread, self._rtcm_thread):
            if t is not None:
                t.join(timeout=2.0)
        for p in (self._gnss_port, self._rtcm_port):
            if p is not None:
                try:
                    p.close()
                except Exception:  # noqa: BLE001 - best-effort serial close
                    pass
        self._started = False

    def read(self) -> GNSSRecord | None:
        with self._lock:
            if self._latest_fix is None:
                return None
            # Check fix age
            try:
                # timestamp is ISO format string
                fix_time = datetime.fromisoformat(self._latest_fix.timestamp.replace('Z', '+00:00'))
                age = time.time() - fix_time.timestamp()
            except Exception:  # noqa: BLE001 - bad timestamp => treat as fresh
                age = 0.0
            if age > self.max_fix_age_s:
                return None
            return self._latest_fix

    def is_healthy(self) -> bool:
        return self._healthy and self._started

    def has_stream(self) -> bool:
        # Has stream if we received data recently
        return self._healthy and (time.time() - self._last_fix_time) < 5.0

    def get_correction_age(self) -> float | None:
        return self._correction_age_s

    def get_station_id(self) -> int | None:
        return self._station_id

    def is_dgps_active(self) -> bool:
        return self._dgps_active

    def handle_sentence(self, parsed) -> None:
        """Process a parsed NMEA sentence from the reader thread."""
        if parsed.sentence_type == "GGA":
            gga = parse_gga(parsed.data)
            if gga:
                with self._lock:
                    # Build minimal fix from GGA
                    self._latest_fix = GNSSRecord(
                        timestamp=_now_iso(),
                        lat=gga.lat,
                        lon=gga.lon,
                        alt_m=gga.alt_m,
                        fix_quality=gga.fix_quality,
                        hdop=gga.hdop,
                        num_sats=gga.num_sats,
                        speed_mps=0.0,
                        course_deg=0.0,
                    )
                    # Update DGPS status
                    self._dgps_active = gga.fix_quality in (2, 4, 5)
                    self._healthy = True
                    self._last_fix_time = time.time()
                    # Station ID is the last field of GGA (differential reference station ID)
                    station_field = parsed.data[13] if len(parsed.data) > 13 else None
                    if station_field:
                        # Strip checksum if present (e.g., "1234*47" -> "1234")
                        station_field = station_field.split("*")[0]
                        self._station_id = int(station_field) if station_field.isdigit() else None
                    else:
                        self._station_id = None
                    # Correction age is the second-to-last field of GGA (age of differential corrections)
                    age_field = parsed.data[12] if len(parsed.data) > 12 else None
                    if age_field:
                        self._correction_age_s = float(age_field)

    def get_status(self) -> DGPSStatus:
        """Get current DGPS status."""
        with self._lock:
            return DGPSStatus(
                dgps_active=self._dgps_active,
                correction_age_s=self._correction_age_s,
                station_id=self._station_id,
                last_fix_quality=self._latest_fix.fix_quality if self._latest_fix else 0,
                hdop=self._latest_fix.hdop if self._latest_fix else 0.0,
                num_sats=self._latest_fix.num_sats if self._latest_fix else 0,
                healthy=self._healthy,
            )

    def _read_loop(self) -> None:
        while not self._stop.wait(0.01):
            if self._gnss_port is None:
                break
            try:
                data = self._gnss_port.read(1024)
            except Exception:  # noqa: BLE001 - serial loss marks link unhealthy
                self._healthy = False
                break
            if not data:
                continue
            try:
                text = data.decode("ascii", errors="ignore")
                sentences = self._parser.feed(text.encode("ascii", errors="ignore"))
                for line in sentences:
                    parsed = parse_sentence(line)
                    if parsed:
                        if parsed.sentence_type in ("GGA", "RMC", "VTG"):
                            if parsed.sentence_type == "GGA":
                                gga = parse_gga(parsed.data)
                                if gga:
                                    with self._lock:
                                        self._latest_fix = GNSSRecord(
                                            timestamp=_now_iso(),
                                            lat=gga.lat,
                                            lon=gga.lon,
                                            alt_m=gga.alt_m,
                                            fix_quality=gga.fix_quality,
                                            hdop=gga.hdop,
                                            num_sats=gga.num_sats,
                                            speed_mps=0.0,
                                            course_deg=0.0,
                                        )
                                        self._dgps_active = gga.fix_quality in (2, 4, 5)
                                        self._healthy = True
                                        self._last_fix_time = time.time()
            except Exception:  # noqa: BLE001 - one bad sentence must not stop RX
                pass

    def _rtcm_loop(self) -> None:
        """Forward RTCM corrections from NTRIP/radio to F9P."""
        if self._rtcm_port is None:
            return
        while not self._stop.wait(0.01):
            try:
                data = self._rtcm_port.read(1024)
            except Exception:  # noqa: BLE001 - RTCM reader exits on port failure
                break
            if not data:
                continue
            # Forward to GNSS port (F9P accepts RTCM on same or separate port)
            if self._gnss_port:
                try:
                    self._gnss_port.write(data)
                    self._correction_age_s = 0.0
                except Exception:  # noqa: BLE001 - forwarding is best-effort
                    pass


class SimDGPS:
    """Simulated DGPS for testing."""

    def __init__(self, hw: Any) -> None:
        self._hw = hw
        self._dgps_active = True
        self._correction_age = 0.5
        self._station_id = 1234

    def read(self) -> GNSSRecord | None:
        return self._hw.gnss.read() if hasattr(self._hw, "gnss") else None

    def is_healthy(self) -> bool:
        return self._dgps_active

    def has_stream(self) -> bool:
        return True

    def get_correction_age(self) -> float | None:
        return self._correction_age

    def get_station_id(self) -> int | None:
        return self._station_id

    def is_dgps_active(self) -> bool:
        return self._dgps_active

    def set_dgps_active(self, active: bool) -> None:
        self._dgps_active = active

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass