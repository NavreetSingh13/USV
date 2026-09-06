"""Unit tests for the pure NMEA 0183 parser (hal/nmea.py)."""

from usv.hal.nmea import (
    GgaFields,
    GNSSRecord,
    NmeaStreamParser,
    RmcFields,
    build_gnss_record,
    compute_checksum,
    parse_dbt,
    parse_dpt,
    parse_gga,
    parse_hdg,
    parse_hdt,
    parse_rmc,
    parse_sentence,
    parse_vtg,
)


def _checksum(body: str) -> str:
    checksum = 0
    for ch in body:
        checksum ^= ord(ch)
    return f"{checksum:02X}"


def _line(sentence_type: str, data: str) -> str:
    body = f"GP{sentence_type},{data}"
    return f"${body}*{_checksum(body)}"


GGA_DATA = "092750.000,5321.6802,N,00630.3372,W,1,8,1.03,61.7,M,55.2,M,,"
RMC_DATA = "092750.000,A,5321.6802,N,00630.3372,W,2.5,120.3,180622,,,A"


def test_compute_checksum_is_stable():
    assert compute_checksum("GPGGA,1,2") == compute_checksum("GPGGA,1,2")
    assert 0 <= compute_checksum("GPGGA,1,2") <= 255


def test_parse_sentence_verifies_checksum():
    good = _line("GGA", GGA_DATA)
    parsed = parse_sentence(good)
    assert parsed is not None
    assert parsed.sentence_type == "GGA"
    assert parsed.talker == "GP"

    bad = good[:-2] + "00"
    assert parse_sentence(bad) is None


def test_parse_sentence_accepts_any_valid_checksum_none_case_sensitive():
    line = _line("GGA", GGA_DATA)
    head, tail = line.rsplit("*", 1)
    # Lower-case hex checksum is still valid NMEA
    lowered = f"{head}*{tail.lower()}"
    assert parse_sentence(lowered) is not None


def test_parse_sentence_rejects_garbage():
    assert parse_sentence("hello world\r\n") is None
    assert parse_sentence("$XX,1*00") is None  # no newline is fine, empty data


def test_parse_gga_extracts_fields():
    fields = parse_gga(GGA_DATA.split(","))
    assert fields is not None
    assert fields.lat == 53.0 + 21.6802 / 60.0
    assert fields.lon == -(6.0 + 30.3372 / 60.0)
    assert fields.fix_quality == 1
    assert fields.num_sats == 8
    assert fields.hdop == 1.03
    assert fields.alt_m == 61.7


def test_parse_rmc_extracts_fields():
    fields = parse_rmc(RMC_DATA.split(","))
    assert fields is not None
    assert fields.status == "A"
    assert fields.speed_knots == 2.5
    assert fields.course_deg == 120.3
    assert fields.timestamp.year == 2022
    assert fields.timestamp.month == 6
    assert fields.timestamp.day == 18


def test_parse_vtg_speed_prefers_kmh_when_present():
    vtg = parse_vtg(["120.3", "T", "", "M", "2.5", "N", "4.63", "K"])
    assert vtg is not None
    assert vtg.course_true_deg == 120.3
    assert vtg.speed_mps == 4.63 / 3.6  # km/h branch takes precedence


def test_parse_hdt_and_hdg():
    assert parse_hdt(["95.2", "T"]).heading_deg == 95.2
    assert parse_hdg(["350.0"]).heading_deg == 350.0
    assert parse_hdt(["361.0", "T"]).heading_deg == 1.0


def test_parse_dpt_and_dbt():
    dpt = parse_dpt(["3.57", "0.1", "20.0"])
    assert dpt is not None
    assert dpt.depth_m == 3.57
    assert dpt.offset_m == 0.1
    assert dpt.max_range_m == 20.0

    dbt = parse_dbt(["5.0", "f", "1.5", "M", "0.8", "F"])
    assert dbt is not None
    assert dbt.depth_m == 1.5


def test_build_gnss_record_prefers_gga():
    gga = parse_gga(GGA_DATA.split(","))
    rmc = parse_rmc(RMC_DATA.split(","))
    record = build_gnss_record(gga, rmc, None)
    assert isinstance(record, GNSSRecord)
    assert record.lat == 53.0 + 21.6802 / 60.0
    assert record.fix_quality == 1
    assert record.num_sats == 8


def test_build_gnss_record_falls_back_to_rmc():
    record = build_gnss_record(None, parse_rmc(RMC_DATA.split(",")), None)
    assert isinstance(record, GNSSRecord)
    assert record.lat == 53.0 + 21.6802 / 60.0
    assert record.speed_mps == 2.5 * 0.514444


def test_build_gnss_record_requires_a_position():
    assert build_gnss_record(None, None, None) is None


def test_stream_parser_assembles_partial_fragments():
    parser = NmeaStreamParser()
    sentence = _line("GGA", GGA_DATA) + "\r\n"
    lines: list[str] = []
    for i in range(0, len(sentence), 3):
        lines += parser.feed(sentence[i : i + 3].encode("ascii"))
    assert lines == [sentence.strip()]


def test_stream_parser_skips_garbage_and_junk_lines():
    parser = NmeaStreamParser()
    good = _line("RMC", RMC_DATA) + "\r\n"
    lines = parser.feed(b"noise\r\n$GARBAGE\r\n" + good.encode("ascii"))
    assert lines == [good.strip()]


def test_stream_parser_buffered_is_bounded_on_garbage():
    parser = NmeaStreamParser()
    assert parser.feed(b"X" * 1000) == []
    assert parser.buffered <= 16


def test_parse_gga_returns_none_for_empty_position():
    assert parse_gga(["123456.00", "", "", "", "", "1"]) is None


def test_source_uses_gga_and_rmc_m_dataclasses_for_typecheck():
    gga: GgaFields | None = parse_gga(GGA_DATA.split(","))
    rmc: RmcFields | None = parse_rmc(RMC_DATA.split(","))
    assert gga is not None and rmc is not None
    assert isinstance(gga, GgaFields) and isinstance(rmc, RmcFields)
