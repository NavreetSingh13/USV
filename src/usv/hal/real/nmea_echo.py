"""Real echo-sounder driver: NMEA DPT/DBT depth over serial.

Many depth sounders emit NMEA 0183 ``DPT`` (depth + transducer offset) or
``DBT`` (depth in feet/meters/fathoms). ``config.protocol`` selects which
sentences are accepted:

- ``"nmea"``     — accept DPT and DBT (default)
- ``"nmea_dpt"`` — accept DPT only
- ``"nmea_dbt"`` — accept DBT only

If the fitted sounder uses a proprietary framing (not NMEA), write a new
``EchoSounderInterface`` driver and register it in ``factory.py``. The exact
sensor model / protocol remains a ``TODO(HARDWARE_VALIDATION)`` until verified
on the bench.

Note on position: the depth record carries the last GNSS fix of the same
control loop (stamped by the executor), not a sensor-embedded position.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from usv.config.schema import EchoSounderConfig
from usv.hal.nmea import (
    DbtFields,
    DptFields,
    ParsedSentence,
    parse_dbt,
    parse_dpt,
)
from usv.hal.ports import SerialPort
from usv.hal.real._base import NowFn, SerialNmeaBase
from usv.models import DepthRecord


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class NMEACompatibleEchoSounder(SerialNmeaBase):
    """NMEA 0183 depth source reading one serial port."""

    _DPT = "nmea_dpt"
    _DBT = "nmea_dbt"

    def __init__(
        self,
        config: EchoSounderConfig,
        port: SerialPort,
        now_fn: NowFn | None = None,
        iso_now: Callable[[], str] = _now_iso,
    ):
        super().__init__(port, now_fn=now_fn)
        self._config = config
        self._iso_now = iso_now
        self._last_depth: DepthRecord | None = None

    def handle_sentence(self, parsed: ParsedSentence) -> None:
        typ = parsed.sentence_type
        depth_m: float | None = None
        if typ == "DPT" and self._config.protocol in ("nmea", self._DPT):
            dpt: DptFields | None = parse_dpt(parsed.data)
            if dpt is not None:
                depth_m = dpt.depth_m
        elif typ == "DBT" and self._config.protocol in ("nmea", self._DBT):
            dbt: DbtFields | None = parse_dbt(parsed.data)
            if dbt is not None:
                depth_m = dbt.depth_m
        if depth_m is None or depth_m < 0.0:
            return
        with self._lock:
            self._last_depth = DepthRecord(
                timestamp=self._iso_now(),
                depth_m=float(depth_m),
                lat=0.0,
                lon=0.0,
                quality="good",
            )

    def read(self) -> DepthRecord | None:
        with self._lock:
            if self._last_depth is None:
                return None
            age = self._age_s()
            if age is not None and age > self._config.max_sample_age_s:
                return None
            return self._last_depth

    def is_healthy(self) -> bool:
        if not self.port_open:
            return False
        with self._lock:
            if self._last_depth is None or self._last_sentence_at is None:
                return False
            age = self._age_s()
            return age is not None and age <= self._config.max_sample_age_s
