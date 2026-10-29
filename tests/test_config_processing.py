from pathlib import Path

import pytest
from pydantic import ValidationError

from icyseas_telemetry.calibration import apply
from icyseas_telemetry.config import (
    CalibrationConfig, Channel, Config, InterpolationConfig, ParserConfig,
    QCConfig, configuration_digest, load_config,
)
from icyseas_telemetry.qc import QCProcessor, aggregate
from icyseas_telemetry.timeutil import parse_ns


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "isiis_dpi" / "instruments.toml"


def example():
    return load_config(EXAMPLE)


def channel(qc=None, **overrides):
    return Channel(key="test.01.temperature", input_field="temperature", value_type="float64",
                   units="degree_Celsius", qc=qc or QCConfig(), **overrides)


def test_example_loads_independent_instruments():
    config = example()
    assert len(config.instruments) == 7
    assert len(config.streams()) == 7
    assert config.instrument_for_stream("ctd.02.csv").serial_number == "DEMO-CTD.02"
    assert config.channels()["acs.01.spectrum"].value_type == "float32_array"
    assert config.channels()["flight.01.heading"].interpolation.method == "circular_linear"


@pytest.mark.parametrize("mutation", ["instrument_key", "stream_key", "channel_key", "device_uuid", "installation_uuid", "stream_uuid", "device_binding", "channel_binding", "field_reference", "traversal", "units"])
def test_rejects_ambiguous_configuration(mutation):
    data = example().model_dump(mode="json")
    first, second = data["instruments"][:2]
    if mutation == "instrument_key":
        second["key"] = first["key"]
    elif mutation == "stream_key":
        second["streams"][0]["key"] = first["streams"][0]["key"]
    elif mutation == "channel_key":
        second["streams"][0]["channels"][1]["key"] = first["streams"][0]["channels"][1]["key"]
    elif mutation in {"device_uuid", "installation_uuid"}:
        second[mutation] = first[mutation]
    elif mutation == "stream_uuid":
        second["streams"][0]["uuid"] = first["streams"][0]["uuid"]
    elif mutation == "device_binding":
        first["streams"][0]["channels"][0]["calibration"]["device_uuid"] = second["device_uuid"]
    elif mutation == "channel_binding":
        first["streams"][0]["channels"][0]["calibration"]["channel_key"] = "ctd.01.salinity"
    elif mutation == "field_reference":
        first["streams"][0]["channels"][0]["input_field"] = "not_a_field"
    elif mutation == "traversal":
        first["streams"][0]["key"] = "../escape"
    elif mutation == "units":
        first["streams"][0]["channels"][0]["calibration"]["output_units"] = "count"
    with pytest.raises(ValidationError):
        Config.model_validate(data)


@pytest.mark.parametrize("data", [
    {"type": "python"},
    {"type": "csv", "delimiter": "xx"},
    {"type": "csv", "has_header": False},
    {"type": "csv", "types": {"x": "object"}},
    {"type": "binary", "record_length": 2, "fields": [{"name": "x", "offset": 0, "type": "float32"}]},
    {"type": "binary", "record_length": 8, "fields": [{"name": "x", "offset": 0, "type": "float32"}, {"name": "y", "offset": 2, "type": "float32"}]},
    {"type": "jsonl", "paths": {"x": "event..x"}},
])
def test_bad_parser_definitions(data):
    with pytest.raises(ValidationError):
        ParserConfig.model_validate(data)


@pytest.mark.parametrize("data", [
    {"method": "linear"}, {"method": "nearest"}, {"method": "previous"},
    {"method": "linear", "max_gap_seconds": -1},
    {"method": "none", "allowed_qc_flags": []},
    {"method": "none", "allowed_qc_flags": [0]},
    {"method": "none", "period": float("nan")},
])
def test_bad_interpolation_definitions(data):
    with pytest.raises(ValidationError):
        InterpolationConfig.model_validate(data)


def test_array_and_text_cannot_use_scalar_processing():
    for value_type in ["text", "float32_array"]:
        with pytest.raises(ValidationError):
            Channel(key="test.01.x", input_field="x", units="1", value_type=value_type,
                    interpolation={"method": "linear", "max_gap_seconds": 1})
        with pytest.raises(ValidationError):
            Channel(key="test.01.x", input_field="x", units="1", value_type=value_type,
                    qc={"gross_range": {"fail": [0, 1]}})


@pytest.mark.parametrize("mutation", ["missing_type", "text_type", "scalar_as_array", "binary_array_as_scalar"])
def test_source_types_and_shapes_are_explicit(mutation):
    data = example().model_dump(mode="json")
    stream = data["instruments"][0]["streams"][0]
    if mutation == "missing_type":
        del stream["parser"]["types"]["temperature_count"]
    elif mutation == "text_type":
        stream["parser"]["types"]["temperature_count"] = "text"
    elif mutation == "scalar_as_array":
        stream["parser"]["types"]["temperature_count"] = "int32_array"
    else:
        data["instruments"][3]["streams"][0]["channels"][0]["value_type"] = "float32"
    with pytest.raises(ValidationError):
        Config.model_validate(data)


@pytest.mark.parametrize("mutation", ["no_calibration_width", "identity_width", "calibrated_int", "calibrated_float32", "binary_width", "nmea_float_width", "nmea_integer_width"])
def test_numeric_output_types_cannot_silently_cast(mutation):
    data = example().model_dump(mode="json")
    ctd = data["instruments"][0]["streams"][0]
    if mutation == "no_calibration_width":
        ctd["channels"][1]["value_type"] = "int32"
    elif mutation == "identity_width":
        ctd["channels"][0]["calibration"].update(method="identity", coefficients=[])
    elif mutation == "calibrated_int":
        ctd["channels"][0]["value_type"] = "int32"
    elif mutation == "calibrated_float32":
        ctd["channels"][0]["value_type"] = "float32"
    elif mutation == "binary_width":
        data["instruments"][3]["streams"][0]["channels"][0]["value_type"] = "float64_array"
    elif mutation == "nmea_float_width":
        data["instruments"][5]["streams"][0]["channels"][0]["value_type"] = "float32"
    else:
        data["instruments"][5]["streams"][0]["channels"][4]["value_type"] = "int64"
    with pytest.raises(ValidationError):
        Config.model_validate(data)


def test_identity_preserves_declared_native_width():
    data = example().model_dump(mode="json")
    temperature = data["instruments"][0]["streams"][0]["channels"][0]
    temperature["value_type"] = "int32"
    temperature["calibration"].update(method="identity", coefficients=[])
    assert Config.model_validate(data).channels()["ctd.01.temperature"].value_type == "int32"


def test_configuration_digest_is_exact_source_bytes():
    source = EXAMPLE.read_bytes()
    assert len(configuration_digest(source)) == 64
    assert configuration_digest(source) != configuration_digest(source + b"\n")
    assert configuration_digest(source) == configuration_digest(bytes(source))


def test_independent_ctd_calibrations():
    config = example()
    one = config.channels()["ctd.01.temperature"]
    two = config.channels()["ctd.02.temperature"]
    device_one = config.instruments[0].device_uuid
    device_two = config.instruments[1].device_uuid
    assert apply(1000, one, device_one, None) == (5.0, "illustrative-2026-01", [])
    assert apply(1000, two, device_two, None) == (8.0, "illustrative-2026-01", [])
    result, revision, diagnostic = apply(1000, one, device_two, None)
    assert result is None and revision is None and "binding" in diagnostic[0]


def test_calibration_methods_and_half_open_validity():
    config = example()
    base = config.channels()["ctd.01.temperature"]
    device = config.instruments[0].device_uuid
    definition = base.calibration.model_dump()
    definition.update(method="polynomial", coefficients=[1, 2, 3],
                      valid_from="2026-01-02T00:00:00Z", valid_until="2026-01-02T00:00:01Z")
    calibrated = base.model_copy(update={"calibration": CalibrationConfig(**definition)})
    timestamp = parse_ns("2026-01-02T00:00:00Z")
    assert apply(2, calibrated, device, timestamp)[0] == 17
    assert apply([0, 1, 2], calibrated, device, timestamp)[0] == [1, 6, 17]
    assert apply(2, calibrated, device, timestamp - 1)[0] is None
    assert apply(2, calibrated, device, timestamp + 1_000_000_000)[0] is None
    assert apply(2, calibrated, device, None)[0] is None
    definition.update(method="identity", coefficients=[], valid_from=None, valid_until=None)
    identity = base.model_copy(update={"calibration": CalibrationConfig(**definition)})
    assert apply(123, identity, device, None)[0] == 123
    assert isinstance(apply(123, identity, device, None)[0], int)
    assert apply(float("inf"), identity, device, None)[0] is None


@pytest.mark.parametrize("update", [
    {"method": "affine", "coefficients": [1]},
    {"method": "polynomial", "coefficients": []},
    {"method": "identity", "coefficients": [1]},
    {"coefficients": [float("inf"), 0]},
    {"valid_from": "2026-01-02T00:00:00", "valid_until": None},
    {"valid_from": 2, "valid_until": 1},
])
def test_bad_calibrations(update):
    definition = example().channels()["ctd.01.temperature"].calibration.model_dump()
    definition.update(update)
    with pytest.raises((ValidationError, ValueError)):
        CalibrationConfig(**definition)


def test_gross_range_and_missing_precedence():
    test_channel = channel(QCConfig(gross_range={"suspect": [0, 10], "fail": [-5, 15]}))
    processor = QCProcessor()
    assert processor.evaluate(test_channel, 5, 0)[0] == 1
    assert processor.evaluate(test_channel, -2, 1)[0] == 3
    assert processor.evaluate(test_channel, 16, 2)[0] == 4
    for missing in [None, float("nan"), float("inf"), "invalid"]:
        assert processor.evaluate(test_channel, missing, 3)[0] == 9
    assert processor.evaluate(test_channel, 15, 4)[0] == 3  # inclusive fail bounds


def test_rate_uses_elapsed_time_and_acquisition_order():
    test_channel = channel(QCConfig(rate_of_change={"suspect": 1, "fail": 3}))
    processor = QCProcessor()
    assert processor.evaluate(test_channel, 0, 0)[0] == 2
    assert processor.evaluate(test_channel, 4, 2_000_000_000)[0] == 3
    assert processor.evaluate(test_channel, 8, 3_000_000_000)[0] == 4
    flag, results = processor.evaluate(test_channel, 8, 3_000_000_000)
    assert flag == 2 and "nonincreasing" in results["rate_of_change"]["reason"]
    assert processor.evaluate(test_channel, 9, 2_000_000_000)[0] == 2
    assert processor.evaluate(test_channel, 9, None)[0] == 2


def test_flatline_is_causal_and_replayable_across_segments():
    test_channel = channel(QCConfig(flatline={"window": 3, "tolerance": 0.1}))
    values = [1, 1.02, 1.04, 2, None, 2, 2, 2]
    uninterrupted = QCProcessor()
    expected = [uninterrupted.evaluate(test_channel, value, index)[0] for index, value in enumerate(values)]
    assert expected == [2, 2, 4, 1, 9, 2, 2, 4]
    restarted = QCProcessor()
    for index, value in enumerate(values[:2]):
        restarted.evaluate(test_channel, value, index)  # stored observations replayed in acquisition order
    assert [restarted.evaluate(test_channel, value, index)[0] for index, value in enumerate(values[2:], 2)] == expected[2:]


@pytest.mark.parametrize("flags,expected", [([1], 1), ([1, 2], 2), ([2, 3], 3), ([3, 4], 4), ([4, 9], 9)])
def test_primary_aggregation(flags, expected):
    assert aggregate({str(index): {"flag": value} for index, value in enumerate(flags)}) == expected


@pytest.mark.parametrize("data", [
    {"gross_range": {"suspect": [-1, 2], "fail": [0, 3]}},
    {"gross_range": {"fail": [2, 1]}},
    {"rate_of_change": {"suspect": 5, "fail": 2}},
    {"flatline": {"window": 1}},
])
def test_invalid_qc_thresholds(data):
    with pytest.raises(ValidationError):
        QCConfig(**data)
