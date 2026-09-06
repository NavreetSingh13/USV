"""Pure NMEA 0183 sentence parsing.

Implements the subset of NMEA 0183 needed by the USV:

- ``GGA`` / ``RMC`` / ``VTG`` — GNSS position, velocity, quality
- ``HDT`` / ``HDG`` — compass heading
- ``DPT`` / ``DBT`` — echo-sounder depth

The module is intentionally pure: no I/O, no threads, no hardware imports,
so every parser is unit-testable on any platform. Real drivers in
``usv.hal.real`` feed serial bytes into :class:`NmeaStreamParser` and merge
the parsed sentences into :class:`usv.models.GNSSRecord` / depth records.

Sentence types are talker-agnostic (GP/GL/GA/GN/BD/II are all accepted), which
keeps the parsers compatible with multi-constellation receivers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from usv.models import GNSSRecord

# $<talker:2><type:3>,<data...>*<checksum:2>
_SENTENCE_RE = re.compile(r"^\$([A-Za-z]{2})([A-Za-z]{3}),(.*)\*([0-9A-Fa-f]{2})")

_HALF = 60.0


@dataclass(frozen=True)
class ParsedSentence:
    """A structurally valid NMEA sentence (checksum verified)."""

    talker: str
    sentence_type: str
    data: tuple[str, ...]


@dataclass(frozen=True)
class GgaFields:
    time_utc: str
    lat: float
    lon: float
    fix_quality: int
    num_sats: int
    hdop: float
    alt_m: float


@dataclass(frozen=True)
class RmcFields:
    timestamp: datetime
    status: str
    lat: float
    lon: float
    speed_knots: float
    course_deg: float


@dataclass(frozen=True)
class VtgFields:
    course_true_deg: float
    speed_mps: float


@dataclass(frozen=True)
class HdtFields:
    heading_deg: float


@dataclass(frozen=True)
class HdgFields:
    heading_deg: float


@dataclass(frozen=True)
class DptFields:
    depth_m: float
    offset_m: float | None
    max_range_m: float | None


@dataclass(frozen=True)
class DbtFields:
    depth_m: float


def compute_checksum(body: str) -> int:
    """XOR of all characters between '$' and '*', as per NMEA 0183."""
    checksum = 0
    for ch in body:
        checksum ^= ord(ch)
    return checksum


def parse_sentence(line: str) -> ParsedSentence | None:
    """Parse a single ``$...`` NMEA line, verifying its checksum.

    Trailing ``\\r`` is tolerated. Returns None for malformed, garbled, or
    checksum-failed lines (they are silently skipped by callers).
    """
    line = line.strip()
    m = _SENTENCE_RE.match(line)
    if m is None:
        return None
    talker, sentence_type, data, checksum_hex = m.groups()
    try:
        expected = int(checksum_hex, 16)
    except ValueError:
        return None
    body = f"{talker}{sentence_type},{data}"
    if compute_checksum(body) != expected:
        return None
    return ParsedSentence(
        talker=talker, sentence_type=sentence_type, data=tuple(data.split(","))
    )


def _to_float(field: str | None) -> float | None:
    if field is None or field.strip() == "":
        return None
    try:
        return float(field)
    except ValueError:
        return None


def _to_int(field: str | None) -> int | None:
    if field is None or field.strip() == "":
        return None
    try:
        return int(field)
    except ValueError:
        return None


def _ddm_to_deg(field: str, int_digits: int, hemisphere: str) -> float | None:
    """Convert NMEA ``ddmm.mmmm`` degrees+minutes to signed decimal degrees.

    ``int_digits`` is 2 for latitude and 3 for longitude (which can exceed
    99 degrees).
    """
    if int_digits <= 0:
        return None
    head = field[:int_digits]
    if head.strip() == "" or not head.isdigit():
        return None
    f = _to_float(field)
    if f is None:
        return None
    deg = int(head)
    minutes = f % 100.0
    value = deg + minutes / _HALF
    if hemisphere in ("S", "W"):
        value = -value
    return value


def _position(
    lat: str | None, ns: str | None, lon: str | None, ew: str | None
) -> tuple[float, float] | None:
    if not lat or not lon or not ns or not ew:
        return None
    la = _ddm_to_deg(lat, 2, ns)
    lo = _ddm_to_deg(lon, 3, ew)
    if la is None or lo is None:
        return None
    return la, lo


def _hms(field: str | None, date_field: str | None = None) -> datetime | None:
    """Combine ``hhmmss.ss`` (and optional ``ddmmyy``) into a UTC timestamp."""
    if not field:
        return None
    try:
        hh = int(field[0:2])
        mm = int(field[2:4])
        ss = int(field[4:6])
        ms = 0
        if "." in field:
            frac = field.split(".")[1]
            ms = int(frac.ljust(6, "0")[:6])
    except (ValueError, IndexError):
        return None
    if not date_field or len(date_field) != 6:
        return None
    try:
        day = int(date_field[0:2])
        month = int(date_field[2:4])
        yy = int(date_field[4:6])
    except ValueError:
        return None
    try:
        return datetime(2000 + yy, month, day, hh, mm, ss, ms, tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_gga(data: Sequence[str]) -> GgaFields | None:
    pos = _position(
        data[1] if len(data) > 1 else None,
        data[2] if len(data) > 2 else None,
        data[3] if len(data) > 3 else None,
        data[4] if len(data) > 4 else None,
    )
    if pos is None:
        return None
    quality = _to_int(data[5]) if len(data) > 5 else None
    if quality is None:
        return None
    return GgaFields(
        time_utc=data[0] if len(data) > 0 else "",
        lat=pos[0],
        lon=pos[1],
        fix_quality=quality,
        num_sats=(_to_int(data[6]) if len(data) > 6 else None) or 0,
        hdop=(_to_float(data[7]) if len(data) > 7 else None) or 0.0,
        alt_m=(_to_float(data[8]) if len(data) > 8 else None) or 0.0,
    )


def parse_rmc(data: Sequence[str]) -> RmcFields | None:
    pos = _position(
        data[2] if len(data) > 2 else None,
        data[3] if len(data) > 3 else None,
        data[4] if len(data) > 4 else None,
        data[5] if len(data) > 5 else None,
    )
    if pos is None:
        return None
    timestamp = _hms(
        data[0] if len(data) > 0 else None,
        data[8] if len(data) > 8 else None,
    )
    if timestamp is None:
        return None
    status = data[1] if len(data) > 1 else "V"
    speed = _to_float(data[6]) if len(data) > 6 else None
    course = _to_float(data[7]) if len(data) > 7 else None
    return RmcFields(
        timestamp=timestamp,
        status=status.upper(),
        lat=pos[0],
        lon=pos[1],
        speed_knots=speed if speed is not None else 0.0,
        course_deg=course if course is not None else 0.0,
    )


def parse_vtg(data: Sequence[str]) -> VtgFields | None:
    course = _to_float(data[0]) if len(data) > 0 else None
    speed_kmh = _to_float(data[6]) if len(data) > 6 else None
    speed_knots = _to_float(data[4]) if len(data) > 4 else None
    if course is None and speed_kmh is None and speed_knots is None:
        return None
    mps = None
    if speed_kmh is not None:
        mps = speed_kmh / 3.6
    elif speed_knots is not None:
        mps = speed_knots * 0.514444
    return VtgFields(
        course_true_deg=course if course is not None else 0.0,
        speed_mps=mps if mps is not None else 0.0,
    )


def parse_hdt(data: Sequence[str]) -> HdtFields | None:
    heading = _to_float(data[0]) if len(data) > 0 else None
    if heading is None:
        return None
    return HdtFields(heading_deg=heading % 360.0)


def parse_hdg(data: Sequence[str]) -> HdgFields | None:
    heading = _to_float(data[0]) if len(data) > 0 else None
    if heading is None:
        return None
    return HdgFields(heading_deg=heading % 360.0)


def parse_dpt(data: Sequence[str]) -> DptFields | None:
    depth = _to_float(data[0]) if len(data) > 0 else None
    if depth is None:
        return None
    offset = _to_float(data[1]) if len(data) > 1 else None
    max_range = _to_float(data[2]) if len(data) > 2 else None
    return DptFields(depth_m=depth, offset_m=offset, max_range_m=max_range)


def parse_dbt(data: Sequence[str]) -> DbtFields | None:
    depth = _to_float(data[2]) if len(data) > 2 else None
    if depth is None:
        return None
    return DbtFields(depth_m=depth)


def build_gnss_record(
    gga: GgaFields | None,
    rmc: RmcFields | None,
    vtg: VtgFields | None,
    fallback_now: datetime | None = None,
) -> GNSSRecord | None:
    """Merge the latest GGA/RMC/VTG into a single GNSSRecord.

    Either GGA or RMC may provide the position; speed/course come from RMC
    (or VTG as a fallback). Returns None when no usable position exists.
    """

    def _valid_position(rec: GgaFields | RmcFields) -> bool:
        return abs(rec.lat) <= 90.0 and abs(rec.lon) <= 180.0

    if gga is not None and _valid_position(gga) and gga.fix_quality > 0:
        lat, lon = gga.lat, gga.lon
        fix_quality = gga.fix_quality
        hdop = gga.hdop
        num_sats = gga.num_sats
        alt_m = gga.alt_m
    elif rmc is not None and rmc.status == "A" and _valid_position(rmc):
        lat, lon = rmc.lat, rmc.lon
        fix_quality = 1
        hdop = 0.0
        num_sats = 0
        alt_m = 0.0
        gga = None
    else:
        return None

    speed_mps = 0.0
    course_deg = 0.0
    if rmc is not None and rmc.status == "A":
        speed_mps = rmc.speed_knots * 0.514444
        course_deg = rmc.course_deg
    elif vtg is not None:
        speed_mps = vtg.speed_mps
        course_deg = vtg.course_true_deg

    ts = fallback_now or datetime.now(timezone.utc)
    if rmc is not None:
        ts = rmc.timestamp
    timestamp = ts.isoformat()

    return GNSSRecord(
        timestamp=timestamp,
        lat=lat,
        lon=lon,
        alt_m=alt_m,
        fix_quality=fix_quality,
        hdop=hdop,
        num_sats=num_sats,
        speed_mps=speed_mps,
        course_deg=course_deg,
    )


class NmeaStreamParser:
    """Assemble raw serial bytes into complete, checksum-valid NMEA sentences.

    Handles partial reads, interleaved garbage, and sentences split across
    ``feed()`` calls. Only complete valid lines are returned.
    """

    _MAX_BUFFER = 256

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[str]:
        self._buffer.extend(data)
        out: list[str] = []
        while True:
            start = self._buffer.find(b"$")
            end = self._buffer.find(b"\n")
            if start == -1:
                # No sentence marker; keep only a small tail in case the
                # marker is split across reads.
                keep = min(len(self._buffer), 16)
                self._buffer = self._buffer[-keep:]
                break
            if end == -1:
                # Sentence in progress — keep from the marker onward.
                self._buffer = self._buffer[start:]
                break
            if end < start:
                # Stray newline before the marker: skip it and re-scan.
                self._buffer = self._buffer[end + 1 :]
                continue
            line = (
                self._buffer[start:end].decode("ascii", errors="replace").rstrip("\r")
            )
            if parse_sentence(line) is not None:
                out.append(line)
            self._buffer = self._buffer[end + 1 :]
        return out

    @property
    def buffered(self) -> int:
        return len(self._buffer)
