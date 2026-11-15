"""Real compass driver: NMEA HDT/HDG over serial.

Many small heading sensors emit NMEA 0183 ``HDT`` (true heading) or ``HDG``
(heading, magnetic). If your magnetometer part uses a different protocol,
implement a new ``CompassInterface`` driver and swap it into ``factory.py``.

The fallback in the navigation stack is GNSS course-over-ground, which is
invalid at ~0 speed — a working compass (or an NMEA heading string) is
recommended before field use (HARDWARE_ASSUMPTIONS.md section 6).
"""

from __future__ import annotations

from usv.config.schema import CompassConfig
from usv.hal.interfaces import CompassInterface
from usv.hal.nmea import HdgFields, HdtFields, ParsedSentence, parse_hdg, parse_hdt
from usv.hal.ports import SerialPort
from usv.hal.real._base import NowFn, SerialNmeaBase


class NMEACompass(SerialNmeaBase, CompassInterface):
    """NMEA 0183 heading source reading one serial port."""

    def __init__(
        self,
        config: CompassConfig,
        port: SerialPort,
        now_fn: NowFn | None = None,
    ):
        super().__init__(port, now_fn=now_fn)
        self._config = config
        self._heading: float | None = None

    def handle_sentence(self, parsed: ParsedSentence) -> None:
        if parsed.sentence_type == "HDT":
            hdt: HdtFields | None = parse_hdt(parsed.data)
            if hdt is not None:
                with self._lock:
                    self._heading = hdt.heading_deg
        elif parsed.sentence_type == "HDG":
            hdg: HdgFields | None = parse_hdg(parsed.data)
            if hdg is not None:
                with self._lock:
                    self._heading = hdg.heading_deg

    def read_heading_deg(self) -> float | None:
        with self._lock:
            if self._heading is None:
                return None
            age = self._age_s()
            if age is not None and age > self._config.max_age_s:
                return None
            return self._heading

    def is_healthy(self) -> bool:
        if not self.port_open:
            return False
        with self._lock:
            if self._heading is None or self._last_sentence_at is None:
                return False
            age = self._age_s()
            return age is not None and age <= self._config.max_age_s
