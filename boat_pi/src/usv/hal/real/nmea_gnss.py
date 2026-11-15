"""Real GNSS driver: NMEA 0183 over serial (RadioLink M10N/SE100-compatible).

Parses GGA/RMC/VTG sentences on a background thread and publishes a merged
``GNSSRecord``. The baud rate and device path must be verified against the
actual module with a serial terminal first (``TODO(HARDWARE_VALIDATION)``);
fast multi-constellation receivers often misconfigure 115200 vs an OEM baud.

The talker is ignored, so GP/GL/GN/BD sentences are all accepted.
"""

from __future__ import annotations

from usv.config.schema import GNSSConfig
from usv.hal.interfaces import GNSSInterface
from usv.hal.nmea import (
    GgaFields,
    ParsedSentence,
    RmcFields,
    VtgFields,
    build_gnss_record,
    parse_gga,
    parse_rmc,
    parse_vtg,
)
from usv.hal.ports import SerialPort
from usv.hal.real._base import NowFn, SerialNmeaBase
from usv.models import GNSSRecord


class NMEAGNSS(SerialNmeaBase, GNSSInterface):
    """NMEA 0183 GNSS receiver reading one serial port."""

    def __init__(
        self,
        config: GNSSConfig,
        port: SerialPort,
        now_fn: NowFn | None = None,
    ):
        super().__init__(port, now_fn=now_fn)
        self._config = config
        self._gga: GgaFields | None = None
        self._rmc: RmcFields | None = None
        self._vtg: VtgFields | None = None
        self._rejected_fix: bool = False

    def handle_sentence(self, parsed: ParsedSentence) -> None:
        typ = parsed.sentence_type
        if typ == "GGA":
            gga = parse_gga(parsed.data)
            if gga is not None:
                with self._lock:
                    self._gga = gga
        elif typ == "RMC":
            rmc = parse_rmc(parsed.data)
            if rmc is not None:
                with self._lock:
                    self._rmc = rmc
        elif typ == "VTG":
            vtg = parse_vtg(parsed.data)
            if vtg is not None:
                with self._lock:
                    self._vtg = vtg

    def read(self) -> GNSSRecord | None:
        with self._lock:
            age = self._age_s()
            if age is None or age > self._config.max_fix_age_s:
                return None
            gga = self._gga
            rmc = self._rmc
            vtg = self._vtg
        rec = build_gnss_record(gga, rmc, vtg)
        if rec is None:
            return None
        if (
            self._config.min_fix_quality is not None
            and rec.fix_quality < self._config.min_fix_quality
        ):
            self._rejected_fix = True
            return None
        if rec.num_sats < self._config.min_satellites:
            self._rejected_fix = True
            return None
        if rec.hdop > 0.0 and rec.hdop > self._config.max_hdop:
            self._rejected_fix = True
            return None
        self._rejected_fix = False
        return rec

    def is_healthy(self) -> bool:
        if not self.port_open:
            return False
        with self._lock:
            if self._last_sentence_at is None:
                return False
            age = self._age_s()
            if age is None or age > self._config.max_fix_age_s:
                return False
        rec = self.read()
        return rec is not None and not self._rejected_fix
