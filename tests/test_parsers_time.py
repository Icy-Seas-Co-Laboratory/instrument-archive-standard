"""Source decoding and UTC precision are independent of archive storage."""

import io
import struct

import pytest

from icyseas_telemetry.config import ParserConfig
from icyseas_telemetry.parsers import iter_csv_records, make_parser
from icyseas_telemetry.timeutil import MAX_NS, MIN_NS, format_ns, numeric_ns, parse_ns


def sentence(body: str) -> bytes:
    checksum = 0
    for char in body:
        checksum ^= ord(char)
    return f"${body}*{checksum:02X}\r\n".encode("ascii")


@pytest.mark.parametrize("value", [MIN_NS, -1_000_000_001, -1, 0, 1, 1_767_312_000_123_456_789, MAX_NS])
def test_nanoseconds_roundtrip(value):
    assert parse_ns(format_ns(value)) == value


def test_explicit_offsets_and_no_float_precision_loss():
    assert parse_ns("2026-01-02T01:30:00.123456789+01:30") == parse_ns("2026-01-02T00:00:00.123456789Z")
    assert parse_ns("1969-12-31T23:59:59.999999999Z") == -1
    assert numeric_ns("1767312000.123456789", "s") == 1_767_312_000_123_456_789
    assert numeric_ns("1000.001", "us") == 1_000_001


@pytest.mark.parametrize("value", ["2026-01-02T00:00:00", "2026-01-02", "2026-01-02T00:00:00.1234567890Z", "2026-01-02T00:00:00+24:00", "1767312000", True, 1.5, MAX_NS + 1])
def test_invalid_or_ambiguous_timestamp_rejected(value):
    with pytest.raises(ValueError):
        parse_ns(value)


@pytest.mark.parametrize("value, unit", [("1.1", "ns"), ("NaN", "s"), ("Infinity", "s"), (1, "guess"), (True, "ns"), ("1e999999", "s"), ("0.00000000100000000000000000000000000001", "s")])
def test_numeric_time_requires_finite_exact_explicit_units(value, unit):
    with pytest.raises(ValueError):
        numeric_ns(value, unit)


def test_csv_header_typed_fields_missing_values_and_native_timestamp():
    parser = make_parser(ParserConfig(type="csv", fieldnames=["time", "count", "seq", "array"],
                                     timestamp_field="time", sequence_field="seq",
                                     types={"count": "int16", "array": "float32_array"}))
    assert parser.is_header(b"time,count,seq,array\r\n")
    payload = b'2026-01-02T00:00:00.000000001Z,17,5,"[1.0,2.0]"\r\n'
    result = parser.parse(payload, event_time_ns=99)
    assert result.valid
    assert result.fields["count"] == 17
    assert result.fields["array"] == [1.0, 2.0]
    assert result.source_sequence == 5
    assert result.event_time_ns == parse_ns("2026-01-02T00:00:00.000000001Z")
    assert result.payload == payload
    missing = parser.parse(b'2026-01-02T00:00:01Z,NA,6,"[3,4]"')
    assert missing.fields["count"] is None


def test_csv_learns_headers_and_handles_quoted_multiline_record():
    parser = make_parser({"type": "csv", "types": {"value": "text"}})
    assert parser.is_header(b"time,value\n")
    assert not parser.is_header(b"time,value\n")
    assert parser.parse(b'now,"a\nb"\n').fields["value"] == "a\nb"


def test_csv_malformed_framing_diagnosed_and_invalid_values_become_missing():
    parser = make_parser(ParserConfig(type="csv", fieldnames=["count"], has_header=False,
                                     types={"count": "uint8"}))
    assert not parser.parse(b"1,2").valid
    assert not parser.parse(b"\xff").valid
    bad = parser.parse(b"-1")
    assert bad.valid and bad.fields["count"] is None
    assert "invalid_field:count" in bad.diagnostics[0]
    assert parser.parse(b"300").fields["count"] is None


def test_jsonl_paths_structured_logs_and_external_time():
    parser = make_parser(ParserConfig(type="jsonl", paths={"value": "sensor.value"},
                                     types={"value": "int64"}))
    payload = b'{"sensor":{"value":9007199254740993},"message":{"level":"INFO","text":"ready"}}\n'
    result = parser.parse(payload, event_time_ns=123, source_timestamp="sidecar")
    assert result.valid
    assert result.fields["value"] == 9_007_199_254_740_993
    assert result.fields["message"]["text"] == "ready"
    assert result.event_time_ns == 123
    assert result.source_timestamp == "sidecar"
    assert result.payload == payload
    assert not parser.parse(b"[]").valid
    assert not parser.parse(b'{"x": NaN}').valid
    assert not parser.parse(b'{"x": Infinity}').valid
    assert not parser.parse(b'{"sensor":{"value":1,"value":2}}').valid
    assert not parser.parse(b"{bad}").valid


def test_float32_width_is_enforced_before_materialization():
    parser = make_parser(ParserConfig(type="jsonl", types={"value": "float32", "array": "float32_array"}))
    result = parser.parse(b'{"value": 0.1, "array": [1e300]}')
    assert result.fields["value"] == struct.unpack("<f", struct.pack("<f", 0.1))[0]
    assert result.fields["array"] is None
    assert any("invalid_field:array" in diagnostic for diagnostic in result.diagnostics)
    assert parser.parse(b'{"value": 1e300}').fields["value"] is None


def test_numeric_source_timestamps_are_explicit():
    parser = make_parser(ParserConfig(type="jsonl", timestamp_field="t"))
    result = parser.parse(b'{"t": 1700000000}', event_time_ns=123)
    assert result.event_time_ns is None
    assert any("timestamp_unit" in diagnostic for diagnostic in result.diagnostics)
    overflow = parser.parse(b'{"t": 1e999}')
    assert overflow.event_time_ns is None and overflow.source_timestamp == "1e999"
    parser = make_parser(ParserConfig(type="jsonl", timestamp_field="t", timestamp_unit="s"))
    assert parser.parse(b'{"t": "1700000000.000000001"}').event_time_ns == 1_700_000_000_000_000_001
    assert parser.parse(b'{"t": 1700000000.000000001}').event_time_ns == 1_700_000_000_000_000_001


def test_csv_file_framing_preserves_quoted_multiline_bytes_and_malformed_tail():
    data = b'col1,col2\r\na,"b\nc"\r\nd,"unclosed\ne,f\n'
    assert list(iter_csv_records(io.BytesIO(data))) == [
        b"col1,col2\r\n", b'a,"b\nc"\r\n', b'd,"unclosed\ne,f\n']


@pytest.mark.parametrize("endian,prefix", [("little", "<"), ("big", ">")])
def test_binary_scalars_arrays_and_exact_256_byte_payload(endian, prefix):
    payload = bytearray(range(256))
    struct.pack_into(prefix + "qf3H", payload, 0, -9_007_199_254_740_993, 1.25, 2, 65535, 4)
    parser = make_parser(ParserConfig(type="binary", record_length=256, endian=endian,
                                     fields=[{"name": "integer", "offset": 0, "type": "int64"},
                                             {"name": "scalar", "offset": 8, "type": "float32"},
                                             {"name": "array", "offset": 12, "type": "uint16", "count": 3}]))
    result = parser.parse(bytes(payload), event_time_ns=11)
    assert result.valid
    assert result.fields == {"integer": -9_007_199_254_740_993, "scalar": 1.25, "array": [2, 65535, 4]}
    assert result.payload == bytes(payload)
    assert result.payload_encoding == "binary"
    assert result.event_time_ns == 11
    assert parser.parse(bytes(payload), event_time_ns=None).event_time_ns is None
    assert not parser.parse(bytes(payload[:-1])).valid


def test_nmea_undated_gga_never_uses_host_calendar_and_external_time_allowed():
    parser = make_parser(ParserConfig(type="nmea"))
    payload = sentence("GNGGA,000000.123456789,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
    result = parser.parse(payload)
    assert result.valid
    assert result.event_time_ns is None
    assert result.source_timestamp == "000000.123456789"
    assert any("missing_date" in diagnostic for diagnostic in result.diagnostics)
    assert result.fields["latitude"] == pytest.approx(48.1173)
    assert result.fields["longitude"] == pytest.approx(11.5166666667)
    assert parser.parse(payload, event_time_ns=17).event_time_ns == 17


def test_nmea_rmc_date_midnight_rollover_and_late_records():
    parser = make_parser(ParserConfig(type="nmea"))
    rmc = parser.parse(sentence("GPRMC,235959.999999999,A,4807.038,N,01131.000,E,1.5,359,010126,,,A"))
    assert rmc.valid
    assert rmc.event_time_ns == parse_ns("2026-01-01T23:59:59.999999999Z")
    def gga(time):
        return parser.parse(sentence(f"GNGGA,{time},4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"))
    assert gga("000000.000000001").event_time_ns == parse_ns("2026-01-02T00:00:00.000000001Z")
    assert gga("235959.5").event_time_ns == parse_ns("2026-01-01T23:59:59.5Z")
    assert gga("000001").event_time_ns == parse_ns("2026-01-02T00:00:01Z")


def test_nmea_invalid_fix_checksum_and_framing_retained():
    parser = make_parser(ParserConfig(type="nmea"))
    payload = sentence("GNRMC,120000,V,,,,,,,020126,,,N")
    result = parser.parse(payload)
    assert not result.valid and result.payload == payload
    assert any("invalid_fix" in diagnostic for diagnostic in result.diagnostics)
    bad_checksum = payload[:-4] + b"FF\r\n"
    assert not parser.parse(bad_checksum).valid
    assert "checksum" in parser.parse(bad_checksum).diagnostics[0]
    assert not parser.parse(b"$GPGGA,120000").valid
    assert not parser.parse(sentence("GPXXX,120000")).valid
    assert not parser.parse(sentence("GPGGA,250000,4807.038,N,01131.000,E,1,08,0.9,545.4,M")).valid


def test_nmea_invalid_checksum_cannot_seed_calendar_reference():
    parser = make_parser(ParserConfig(type="nmea"))
    payload = sentence("GPRMC,235959,A,4807.038,N,01131.000,E,1.5,359,010126,,,A")
    parser.parse(payload.replace(b"235959", b"235958"))
    gga = sentence("GPGGA,000000,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
    assert parser.parse(gga).event_time_ns is None


def test_invalid_nmea_fix_cannot_supply_a_calendar_reference():
    parser = make_parser({"type": "nmea"})
    def sentence(body):
        checksum = 0
        for character in body:
            checksum ^= ord(character)
        return f"${body}*{checksum:02X}".encode()
    invalid = parser.parse(sentence("GNRMC,235959,V,4807.038,N,01131.000,E,1,0,010126,,,N"))
    assert not invalid.valid
    gga = sentence("GNGGA,000000,4807.038,N,01131.000,E,1,08,0.9,10,M,0,M,,")
    assert parser.parse(gga).event_time_ns is None
    supplied = parse_ns("2026-02-03T00:00:00Z")
    assert parser.parse(gga, event_time_ns=supplied).event_time_ns == supplied
    # An already established reference must not override an explicit external
    # absolute date attached to an otherwise undated GGA record.
    later = parse_ns("2026-02-04T00:00:00Z")
    assert parser.parse(gga, event_time_ns=later).event_time_ns == later
