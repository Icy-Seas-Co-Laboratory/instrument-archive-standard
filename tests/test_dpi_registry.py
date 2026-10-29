"""Source-derived contracts without depending on the original deployment path."""
from decimal import Decimal
from pathlib import Path

from icyseas_telemetry.config import parse_config
from icyseas_telemetry.dpi_registry import PUBLISHERS, build_configuration
from icyseas_telemetry.parsers import make_parser


def test_registry_expresses_unknowns_without_fabricating_metadata():
    config = parse_config(build_configuration().encode())
    assert len(config.instruments) == 9
    assert len(config.channels()) == 58
    assert all(instrument.manufacturer is None and instrument.model is None
               and instrument.serial_number is None for instrument in config.instruments)
    assert config.channels()["ctd.01.temperature"].units is None
    assert config.channels()["ctd.01.temperature"].physical is False
    assert config.channels()["ad1216.01.oxygen_voltage"].units == "V"
    assert config.channels()["inclinometer.01.acceleration_x"].units == "milliG"
    assert all(channel.calibration is None and channel.qc.status == "not_evaluated"
               and channel.interpolation.method == "none" for channel in config.channels().values())
    assert all(stream.parser.timestamp_utc_offset_seconds is None for stream in config.streams().values())
    assert build_configuration() == build_configuration()
    assert config.archive.deployment_uuid != parse_config(build_configuration("other").encode()).archive.deployment_uuid


def test_native_labview_clock_and_gps_time_are_distinct():
    # GPS Publisher-2022-07-21 18-07-13.021.csv, line 2.
    payload = (b"3741300434.105721,GPGGA,020718.47,5747.40990099999998,N,14729.7420770000008,W,"
               b"2,9,0.90000000000000002,1.39999999999999991,M,7.92999999999999971,M,1.2,seconds,0001,6\r\n")
    unknown = parse_config(build_configuration().encode()).streams()["gps.01.samples"]
    native = make_parser(unknown.parser).parse(payload)
    assert native.valid and native.event_time_ns is None
    assert native.source_timestamp == "3741300434.105721"
    assert native.fields["utc_time_of_day"] == "020718.47"
    assert native.fields["station_id"] == "0001"
    assert native.fields["latitude_native"] == 5747.40990099999998
    declared = parse_config(build_configuration(labview_utc_offset_seconds=0).encode()).streams()["gps.01.samples"]
    record = make_parser(declared.parser).parse(payload)
    assert record.event_time_ns == 1658455634105721000
    assert record.payload == payload
    # This is a source time-of-day comparison, without inventing a GPS date.
    native_tod = Decimal(record.event_time_ns % 86400000000000) / Decimal(10**9)
    assert Decimal(2*3600 + 7*60) + Decimal("18.47") - native_tod == Decimal("4.364279")


def test_inclinometer_hex_checksum_and_flow_signed_integer():
    config = parse_config(build_configuration(labview_utc_offset_seconds=0).encode())
    # Inclinometer Publisher-2022-07-21 16-12-31.752.csv, line 4.
    payload = (b"3741293553.81948805,957.210000000000035,-10.2100000000000008,14.9900000000000002,"
               b"0.51000000000000001,89.128,10,5C,5C\r\n")
    parser = make_parser(config.streams()["inclinometer.01.samples"].parser)
    record = parser.parse(payload)
    assert record.valid and record.fields["received_checksum"] == "5C"
    assert record.fields["acceleration_x"] == 957.21
    mismatch = parser.parse(payload.replace(b"5C,5C", b"5C,5D"))
    assert not mismatch.valid and any("integrity_fields_disagree" in item for item in mismatch.diagnostics)
    # Flowmeter Publisher-2022-07-21 18-07-09.011.csv, line 2.
    flow = make_parser(config.streams()["flowmeter.01.samples"].parser).parse(
        b"3741300429.32641077,-00086,00085\r\n")
    assert flow.valid and flow.fields["horizontal_speed"] == -86
    assert flow.fields["vertical_speed"] == 85


def test_committed_registry_matches_declared_pilot_interpretation():
    path = Path(__file__).resolve().parents[1] / "reference_deployments/SKQ202210S-Transect8/instruments.toml"
    assert path.read_text() == build_configuration(labview_utc_offset_seconds=0)
    config = parse_config(path.read_bytes())
    assert all(stream.parser.timestamp_utc_offset_seconds == 0 for stream in config.streams().values())
    for publisher in PUBLISHERS.values():
        assert len(publisher.header.split(",")) == len(publisher.fieldnames)


def test_ctd_reported_quantity_has_no_assumed_scientific_units():
    # CTD 1 Publisher-2022-07-21 16-10-10.215.csv, line 2.
    payload = (b"3741293410.40489101,12.4745000000000008,0.24257999999999999,-0.214,"
               b"-0.212527038,1.67700000000000005,1458.85699999999997\r\n")
    config = parse_config(build_configuration(labview_utc_offset_seconds=0).encode())
    record = make_parser(config.streams()["ctd.01.samples"].parser).parse(payload)
    assert record.valid
    assert record.fields["temperature"] == 12.4745
    assert record.fields["pressure"] == -0.214
    assert record.fields["sound_velocity"] == 1458.857
    assert record.payload == payload
    channel = config.channels()["ctd.01.temperature"]
    assert channel.units is None and channel.calibration is None
