"""Configuration wizard defaults stay conservative and reuse actual IAS parsing."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from icyseas_ias import Archive
from icyseas_ias.config import parse_config
from icyseas_ias.explorer_config import (
    MAX_SAMPLE_BYTES, PreviewRequest, SaveRequest, preview_configuration,
    probe_sources, save_configuration,
)
from icyseas_ias.explorer_management import create_explorer_app
from icyseas_ias.timeutil import parse_ns


@pytest.fixture
def sources(tmp_path):
    root = tmp_path / "imports"
    root.mkdir()
    (root / "sensor.csv").write_text("timestamp,temp_count,code\n2026-01-02T00:00:00.000000001Z,2000,00123\n2026-01-02T00:00:01.000000002Z,2001,00456\n")
    return root


def draft(root, paths=None, **options):
    probe = probe_sources(root, paths or ["sensor.csv"])
    return PreviewRequest(deployment_name="Provisional deployment", streams=probe["streams"], **options)


def save_request(preview, **changes):
    return SaveRequest(**{"filename": "instruments.toml", "toml": preview["toml"], "digest": preview["digest"], "sources": preview["mappings"], **changes})


def test_csv_probe_conservative_metadata_and_exact_native_compact_ingestion(sources, tmp_path):
    probe = probe_sources(sources, ["sensor.csv"])
    stream = probe["streams"][0]
    assert stream["parser_type"] == "csv" and stream["has_header"]
    assert stream["timestamp_field"] == "timestamp" and stream["timestamp_format"] == "iso8601"
    assert stream["timestamp_basis"] == "unknown" and stream["timestamp_unit"] is None
    assert stream["sample_count"] == 2
    fields = {field["name"]: field for field in stream["fields"]}
    assert fields["timestamp"]["value_type"] == "text" and fields["timestamp"]["included"] is False
    assert fields["temp_count"]["value_type"] == "int64" and fields["temp_count"]["units"] is None
    assert fields["code"]["value_type"] == "text"
    assert any("leading zeros" in warning for warning in stream["warnings"])
    preview = preview_configuration(sources, draft(sources))
    assert preview["validation"]["valid"], preview
    parsed = parse_config(preview["toml"].encode())
    config_stream = next(iter(parsed.streams().values()))
    instrument = parsed.instruments[0]
    assert parsed.archive.version == "0.2.0" and parsed.archive.platform_name == "Unknown platform"
    assert instrument.manufacturer is instrument.model is instrument.serial_number is None
    assert instrument.role == "unclassified" and config_stream.nominal_rate_hz is None
    assert all(channel.calibration is None and not channel.physical and channel.qc.status == "not_evaluated" and channel.interpolation.method == "none" for channel in config_stream.channels)
    saved = save_configuration(sources, save_request(preview))
    assert saved == {"path": "instruments.toml", "label": "instruments.toml", "streams": [{"key": "instrument_1.records", "label": "instrument_1.records"}]}
    saved_config = parse_config((sources / saved["path"]).read_bytes())
    assert saved_config.archive.deployment_uuid == parsed.archive.deployment_uuid
    assert saved_config.instruments[0].device_uuid == instrument.device_uuid
    archive = Archive.create(tmp_path / "archive", sources / saved["path"])
    with archive.writer() as writer:
        writer.ingest("instrument_1.records", sources / "sensor.csv")
        writer.seal()
    rows = archive.observations("instrument_1.temp_count")
    assert rows[0]["value"] == rows[0]["native_value"] == 2000
    assert rows[0]["event_time_ns"] == parse_ns("2026-01-02T00:00:00.000000001Z")
    assert rows[1]["event_time_ns"] == parse_ns("2026-01-02T00:00:01.000000002Z")
    assert all(row["qc"] == 2 and row["units"] is None for row in rows)
    assert archive.observations("instrument_1.code")[0]["value"] == "00123"
    assert archive.validate()["valid"]


def test_numeric_epoch_never_inferred_requires_explicit_unit_preserves_ns(sources, tmp_path):
    (sources / "numeric.csv").write_text("time_ns,value\n1767312000000000001,12\n1767312000000000002,13\n")
    request = draft(sources, ["numeric.csv"])
    stream = request.streams[0]
    assert stream.timestamp_field == "time_ns" and stream.timestamp_format == "none" and stream.timestamp_unit is None
    assert not preview_configuration(sources, request)["validation"]["valid"]
    stream.timestamp_field = None
    unknown = preview_configuration(sources, request)
    assert unknown["validation"]["valid"]
    assert any("event time remains unknown" in message for message in unknown["warnings"])
    stream.timestamp_field = "time_ns"
    stream.timestamp_format = "unix"
    missing_unit = preview_configuration(sources, request)
    assert not missing_unit["validation"]["valid"]
    assert "explicit unit" in missing_unit["validation"]["errors"][0]
    stream.timestamp_unit = "ns"
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    save_configuration(sources, save_request(preview))
    archive = Archive.create(tmp_path / "numeric-archive", sources / "instruments.toml")
    with archive.writer() as writer:
        writer.ingest("instrument_1.records", sources / "numeric.csv")
    assert [row["event_time_ns"] for row in archive.observations("instrument_1.value")] == [1767312000000000001, 1767312000000000002]


def test_naive_dates_and_headerless_rows_require_review(sources):
    (sources / "headerless.csv").write_text("2026-01-02T00:00:00,42\n2026-01-02T00:00:01,43\n")
    stream = probe_sources(sources, ["headerless.csv"])["streams"][0]
    assert not stream["has_header"]
    assert [field["name"] for field in stream["fields"]] == ["column_1", "column_2"]
    assert stream["timestamp_field"] is None and stream["timestamp_format"] == "none"
    assert stream["sample_count"] == 2
    request = draft(sources, ["headerless.csv"])
    assert preview_configuration(sources, request)["validation"]["valid"]
    request.streams[0].timestamp_field = "column_1"
    request.streams[0].timestamp_format = "iso8601"
    invalid = preview_configuration(sources, request)
    assert not invalid["validation"]["valid"]
    assert any("explicit UTC offset" in error for error in invalid["validation"]["errors"])
    (sources / "all-text.csv").write_text("name,status\nalpha,running\nbeta,stopped\n")
    all_text = probe_sources(sources, ["all-text.csv"])["streams"][0]
    assert not all_text["has_header"] and all_text["sample_count"] == 3


def test_nested_json_integer_types_mixed_values_boolean_and_arrays(sources, tmp_path):
    rows = [{"timestamp": "2026-01-02T00:00:00.000000001Z", "sensor": {"exact": 9007199254740993, "unsigned": 18446744073709551615, "overflow": 18446744073709551616, "mixed": 9007199254740993, "text": 1, "boolean": True, "array": [1, 2]}},
            {"timestamp": "2026-01-02T00:00:01Z", "sensor": {"exact": 9007199254740995, "unsigned": 18446744073709551614, "overflow": 18446744073709551617, "mixed": 1.5, "text": "unknown", "boolean": False, "array": [3, 4]}}]
    (sources / "events.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    stream = probe_sources(sources, ["events.jsonl"])["streams"][0]
    assert stream["parser_type"] == "jsonl"
    types = {field["name"]: field["value_type"] for field in stream["fields"]}
    assert types == {"timestamp": "text", "sensor.exact": "int64", "sensor.unsigned": "uint64", "sensor.overflow": "text", "sensor.mixed": "text", "sensor.text": "text", "sensor.boolean": "text", "sensor.array": "text"}
    request = draft(sources, ["events.jsonl"])
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    config = parse_config(preview["toml"].encode())
    assert config.streams()["instrument_1.records"].parser.paths["sensor.exact"] == "sensor.exact"
    save_configuration(sources, save_request(preview))
    archive = Archive.create(tmp_path / "json-archive", sources / "instruments.toml")
    with archive.writer() as writer:
        writer.ingest("instrument_1.records", sources / "events.jsonl")
    assert archive.observations("instrument_1.sensor.exact")[0]["value"] == 9007199254740993
    assert archive.observations("instrument_1.sensor.unsigned")[0]["value"] == 18446744073709551615
    assert archive.observations("instrument_1.sensor.overflow")[0]["value"] == "18446744073709551616"


def test_probe_sampling_limits_records_fields_and_unsupported_binary(sources):
    (sources / "many.csv").write_text("timestamp,value\n" + "2026-01-02T00:00:00Z,1\n" * 300)
    stream = probe_sources(sources, ["many.csv"])["streams"][0]
    assert stream["sample_count"] == 100
    assert any("100 data records" in warning for warning in stream["warnings"])
    (sources / "big.csv").write_bytes(b"timestamp,value\n2026-01-02T00:00:00Z,1\n" + b'"' + b"x" * MAX_SAMPLE_BYTES)
    bounded = probe_sources(sources, ["big.csv"])["streams"][0]
    assert bounded["sample_count"] == 1
    assert any("bytes" in warning for warning in bounded["warnings"])
    (sources / "wide.csv").write_text(",".join(f"field_{i}" for i in range(129)) + "\n" + ",".join("1" for _ in range(129)) + "\n")
    assert probe_sources(sources, ["wide.csv"])["streams"][0]["parser_type"] == "unsupported"
    for name, payload in [("binary.bin", b"\x00\x01\xff"), ("empty.csv", b""), ("partial.csv", b'"unterminated'), ("ascii.bin", b"1234,5678\n")]:
        (sources / name).write_bytes(payload)
        unsupported = probe_sources(sources, [name])["streams"][0]
        assert unsupported["parser_type"] == "unsupported", unsupported
        assert unsupported["warnings"]


def test_nested_json_bounds_and_ambiguous_paths_are_explicit(sources):
    deep = {"value": 1}
    for index in range(12):
        deep = {f"level_{index}": deep}
    for name, obj in [("deep.jsonl", deep), ("dots.jsonl", {"sensor.value": 1}), ("empty-key.jsonl", {"": 1})]:
        (sources / name).write_text(json.dumps(obj) + "\n")
        stream = probe_sources(sources, [name])["streams"][0]
        assert stream["parser_type"] == "unsupported" and stream["warnings"]
    (sources / "duplicate.jsonl").write_text('{"value":1,"value":2}\n')
    assert probe_sources(sources, ["duplicate.jsonl"])["streams"][0]["parser_type"] == "unsupported"


def test_toml_string_escaping_operator_units_and_grouped_instruments(sources):
    (sources / "second.csv").write_text("timestamp,temp_count\n2026-01-02T00:00:00Z,3\n")
    request = draft(sources, ["sensor.csv", "second.csv"])
    request.deployment_name = 'A "quoted" deployment\n[not_a_table] # comment'
    for stream in request.streams:
        stream.instrument_key = "shared"
        stream.stream_key = "shared.first" if stream.source == "sensor.csv" else "shared.second"
        stream.manufacturer = 'Example "Corp"'
        stream.model = "Operator supplied"
        stream.serial_number = "000123"
        stream.role = "temperature"
        next(field for field in stream.fields if field.name == "temp_count").units = "counts"
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    config = parse_config(preview["toml"].encode())
    assert len(config.instruments) == 1
    assert config.archive.deployment_name == request.deployment_name
    assert config.instruments[0].manufacturer == 'Example "Corp"'
    assert len(config.channels()) == 3
    assert config.channels()["shared.temp_count"].units == "counts"
    assert any(key in config.channels() for key in ("shared.second.temp_count", "shared.first.temp_count"))
    assert all(not channel.physical and channel.calibration is None for channel in config.channels().values())


def test_preview_and_save_parser_mismatch_and_source_mutation(sources):
    request = draft(sources)
    timestamp_field = next(field for field in request.streams[0].fields if field.name == "timestamp")
    timestamp_field.value_type = "int64"
    timestamp_field.included = True
    invalid = preview_configuration(sources, request)
    assert not invalid["validation"]["valid"]
    assert any("invalid_field:timestamp" in error for error in invalid["validation"]["errors"])
    preview = preview_configuration(sources, draft(sources))
    (sources / "sensor.csv").write_text("changed,field\nhello,world\n")
    with pytest.raises(HTTPException) as mismatch:
        save_configuration(sources, save_request(preview))
    assert mismatch.value.status_code == 422
    assert not (sources / "instruments.toml").exists()


def test_malformed_rows_warning_and_parser_validation_error(sources):
    (sources / "bad.csv").write_text("timestamp,value\n2026-01-02T00:00:00Z,1\n2026-01-02T00:00:01Z,2,extra\n")
    stream = probe_sources(sources, ["bad.csv"])["streams"][0]
    assert stream["parser_type"] == "csv" and any("expected 2" in warning for warning in stream["warnings"])
    preview = preview_configuration(sources, draft(sources, ["bad.csv"]))
    assert not preview["validation"]["valid"]
    assert any("expected 2 CSV fields" in error for error in preview["validation"]["errors"])


def test_save_digest_collision_filename_and_symlink_guards(sources, tmp_path):
    preview = preview_configuration(sources, draft(sources))
    with pytest.raises(ValueError, match="digest"):
        save_configuration(sources, save_request(preview, digest="0" * 64))
    for filename in ["../escape.toml", "/tmp/escape.toml", "nested/file.toml", "name.txt", "bad..toml"]:
        with pytest.raises(ValueError, match="filename"):
            save_configuration(sources, save_request(preview, filename=filename))
    saved = save_configuration(sources, save_request(preview))
    with pytest.raises(HTTPException) as collision:
        save_configuration(sources, save_request(preview))
    assert collision.value.status_code == 409
    assert (sources / saved["path"]).read_text() == preview["toml"]
    assert probe_sources(sources, ["sensor.csv"])["suggested_filename"] == "generated-instruments.toml"
    outside = tmp_path / "outside.toml"
    outside.write_text("do not overwrite")
    (sources / "linked.toml").symlink_to(outside)
    with pytest.raises(ValueError, match="Symlink"):
        save_configuration(sources, save_request(preview, filename="linked.toml"))
    assert outside.read_text() == "do not overwrite"
    (sources / "linked.csv").symlink_to(sources / "sensor.csv")
    with pytest.raises(ValueError, match="Symlink"):
        probe_sources(sources, ["linked.csv"])
    with pytest.raises(ValueError):
        probe_sources(sources, ["../outside.toml"])


def test_iso_and_labview_timestamp_controls_are_explicit(sources):
    (sources / "clock.csv").write_text("native_time,value\n3840148800.000000001,1\n")
    request = draft(sources, ["clock.csv"])
    stream = request.streams[0]
    assert stream.timestamp_field is None
    stream.timestamp_field = "native_time"
    stream.timestamp_format = "labview"
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"]
    assert any("unresolved_time_reference" in message for message in preview["warnings"])
    stream.timestamp_utc_offset_seconds = 0
    resolved = preview_configuration(sources, request)
    assert resolved["validation"]["valid"]
    assert not any("unresolved_time_reference" in message for message in resolved["warnings"])
    stream.timestamp_format = "iso8601"
    assert not preview_configuration(sources, request)["validation"]["valid"]


def test_http_configuration_workflow_and_bounded_inputs(sources, tmp_path):
    with TestClient(create_explorer_app(tmp_path / "archives", sources, tmp_path / "state")) as client:
        probe = client.post("/explorer/configurations/probe", json={"sources": ["sensor.csv"]})
        assert probe.status_code == 200 and probe.json()["suggested_filename"] == "instruments.toml"
        streams = probe.json()["streams"]
        streams[0].update(manufacturer="   ", model="", serial_number="", role=" ")
        streams[0]["fields"][1]["units"] = ""
        preview = client.post("/explorer/configurations/preview", json={"deployment_name": "HTTP wizard", "streams": streams})
        assert preview.status_code == 200 and preview.json()["validation"]["valid"], preview.text
        body = {"filename": "instruments.toml", **{key: preview.json()[key] for key in ("toml", "digest")}, "sources": preview.json()["mappings"]}
        saved = client.post("/explorer/configurations", json=body)
        assert saved.status_code == 201
        assert client.post("/explorer/configurations", json=body).status_code == 409
        assert client.get("/explorer/candidates").json()["configs"][0]["path"] == "instruments.toml"
        assert client.post("/explorer/configurations/probe", json={"sources": ["sensor.csv"] * 17}).status_code == 422
        assert client.post("/explorer/configurations/probe", json={"sources": ["a" * 1025]}).status_code == 422
        assert client.post("/explorer/configurations/probe", json={"sources": ["../escape"]}).status_code == 422
        invalid_stream = deepcopy(streams[0])
        invalid_stream["fields"] = invalid_stream["fields"] * 50
        assert client.post("/explorer/configurations/preview", json={"deployment_name": "Too many", "streams": [invalid_stream]}).status_code == 422


def test_sources_without_selected_channels_are_skipped(sources):
    (sources / "clock-only.csv").write_text("timestamp\n2026-01-02T00:00:00Z\n")
    request = draft(sources, ["clock-only.csv"])
    stream = request.streams[0]
    assert stream.timestamp_field == "timestamp" and not stream.fields[0].included
    preview = preview_configuration(sources, request)
    assert not preview["validation"]["valid"]
    assert "Select at least one channel" in preview["validation"]["errors"][0]
    assert preview["mappings"] == []
    stream.fields[0].included = True
    assert preview_configuration(sources, request)["validation"]["valid"]

    request = draft(sources, ["clock-only.csv", "sensor.csv"])
    skipped = next(stream for stream in request.streams if stream.source == "clock-only.csv")
    skipped.timestamp_format = "none"
    (sources / "clock-only.csv").unlink()
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    assert [mapping["path"] for mapping in preview["mappings"]] == ["sensor.csv"]
    assert set(parse_config(preview["toml"].encode()).streams()) == {preview["mappings"][0]["stream"]}
    save_configuration(sources, save_request(preview))


def test_missing_tokens_are_data_not_a_header_and_generated_ingestion_retains_them(sources, tmp_path):
    (sources / "missing-first.csv").write_text("NA,NaN\n1,2\n3,4\n")
    stream = probe_sources(sources, ["missing-first.csv"])["streams"][0]
    assert not stream["has_header"] and stream["sample_count"] == 3
    assert [field["name"] for field in stream["fields"]] == ["column_1", "column_2"]
    preview = preview_configuration(sources, draft(sources, ["missing-first.csv"]))
    assert preview["validation"]["valid"], preview
    save_configuration(sources, save_request(preview))
    archive = Archive.create(tmp_path / "missing-first", sources / "instruments.toml")
    with archive.writer() as writer:
        writer.ingest("instrument_1.records", sources / "missing-first.csv")
    assert len(archive.records()) == 3
    rows = archive.observations("instrument_1.column_1")
    assert len(rows) == 3 and rows[0]["value"] is None and rows[0]["qc"] == 9
    assert [row["value"] for row in rows[1:]] == [1, 3]


def test_decimal_json_evidence_is_exact_and_rounded_parser_values_block_save(sources):
    (sources / "decimal.jsonl").write_text('{"time":1767312000000000001.0,"value":9007199254740993.0}\n')
    stream = probe_sources(sources, ["decimal.jsonl"])["streams"][0]
    fields = {field["name"]: field for field in stream["fields"]}
    assert fields["value"]["examples"] == ["9007199254740993.0"]
    assert fields["value"]["value_type"] == "text" and "precision" in fields["value"]["evidence"]
    request = draft(sources, ["decimal.jsonl"])
    request.streams[0].timestamp_field = None
    request.streams[0].fields[0].included = True
    invalid = preview_configuration(sources, request)
    assert not invalid["validation"]["valid"]
    assert any("JSON decimal precision" in error for error in invalid["validation"]["errors"])
    with pytest.raises(HTTPException) as unsafe:
        save_configuration(sources, save_request(invalid))
    assert unsafe.value.status_code == 422
    # Timestamp tokens have an existing exact-decimal IAS parser path.
    request.streams[0].timestamp_field = "time"
    request.streams[0].timestamp_format = "unix"
    request.streams[0].timestamp_unit = "ns"
    request.streams[0].fields[1].included = False
    precise_time = preview_configuration(sources, request)
    assert precise_time["validation"]["valid"], precise_time


def test_csv_leading_zero_decimal_codes_and_reserved_channel_names(sources):
    (sources / "codes.csv").write_text("records,code\n1,001.0\n2,002.0\n")
    request = draft(sources, ["codes.csv"])
    fields = {field.name: field for field in request.streams[0].fields}
    assert fields["code"].value_type == "text" and "leading zeros" in fields["code"].evidence
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    config = parse_config(preview["toml"].encode())
    assert "instrument_1.records.records" in config.channels()


def test_reviewed_missing_policy_can_preserve_na_text_codes(sources, tmp_path):
    (sources / "regions.csv").write_text("region,value\nNA,1\nEU,2\n")
    request = draft(sources, ["regions.csv"])
    assert request.streams[0].missing_values == ["", "NA", "NaN"]
    assert any("including text" in warning for warning in probe_sources(sources, ["regions.csv"])["warnings"])
    region = next(field for field in request.streams[0].fields if field.name == "region")
    assert region.value_type == "text" and "missing-token policy" in region.evidence
    request.streams[0].missing_values = ["", "NaN"]
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    config = parse_config(preview["toml"].encode())
    assert config.streams()["instrument_1.records"].parser.missing_values == ["", "NaN"]
    save_configuration(sources, save_request(preview))
    archive = Archive.create(tmp_path / "regions", sources / "instruments.toml")
    with archive.writer() as writer:
        writer.ingest("instrument_1.records", sources / "regions.csv")
    assert [row["value"] for row in archive.observations("instrument_1.region")] == ["NA", "EU"]
    with pytest.raises(ValueError):
        PreviewRequest(deployment_name="Bounded", streams=[{**request.streams[0].model_dump(), "missing_values": ["x"] * 33}])
    with pytest.raises(ValueError):
        PreviewRequest(deployment_name="Bounded", streams=[{**request.streams[0].model_dump(), "missing_values": ["x" * 65]}])


def test_source_revalidation_rejects_missing_json_paths_but_allows_present_null(sources):
    (sources / "changing.jsonl").write_text('{"sensor":{"value":1}}\n')
    preview = preview_configuration(sources, draft(sources, ["changing.jsonl"]))
    assert preview["validation"]["valid"]
    (sources / "changing.jsonl").write_text('{"other":{"value":1}}\n')
    with pytest.raises(HTTPException) as changed:
        save_configuration(sources, save_request(preview))
    assert changed.value.status_code == 422
    assert any("not found in any sampled record" in error for error in changed.value.detail["validation"]["errors"])
    (sources / "changing.jsonl").write_text('{"sensor":{"value":null}}\n')
    assert save_configuration(sources, save_request(preview))["path"] == "instruments.toml"


def test_576_rolling_files_group_into_nine_folder_streams_and_preview_all_mappings(sources):
    counts = [6, 13, 228, 227, 32, 5, 5, 19, 41]
    labels = []
    for folder_index, count in enumerate(counts, 1):
        folder = sources / "deployment" / f"Instrument {folder_index}"
        folder.mkdir(parents=True)
        for chunk in range(count):
            path = folder / f"chunk-{chunk:03d}.csv"
            path.write_text(("Time,Raw Signal [V]\n" if chunk == 0 else "\n") + f"3741301429.29596376,{chunk + 1}.5\n")
            labels.append(path.relative_to(sources).as_posix())
    probe = probe_sources(sources, labels)
    assert len(probe["streams"]) == 9
    assert probe["suggested_deployment_name"] == "deployment"
    assert sorted(stream["source_count"] for stream in probe["streams"]) == sorted(counts)
    assert sum(stream["sampled_source_count"] for stream in probe["streams"]) == 576
    assert {path for stream in probe["streams"] for path in stream["sources"]} == set(labels)
    for stream in probe["streams"]:
        assert stream["instrument_key"].startswith("instrument_")
        assert stream["timestamp_field"] == "Time" and stream["timestamp_format"] == "none"
        assert not next(field for field in stream["fields"] if field["name"] == "Time")["included"]
        signal = next(field for field in stream["fields"] if field["name"] == "Raw Signal [V]")
        assert signal["units"] == "V" and "Literal unit label" in signal["evidence"]
        assert sum(option["has_header"] for option in stream["source_options"]) == 1
        assert all(option["skip_blank_lines"] for option in stream["source_options"])
        stream["timestamp_format"] = "labview"
        stream["timestamp_utc_offset_seconds"] = 0
    preview = preview_configuration(sources, PreviewRequest(deployment_name="Explicit operator clock", streams=probe["streams"]))
    assert preview["validation"]["valid"], preview["validation"]["errors"]
    assert len(preview["mappings"]) == 576
    assert len({mapping["stream"] for mapping in preview["mappings"]}) == 9
    assert {mapping["path"] for mapping in preview["mappings"]} == set(labels)
    assert len(parse_config(preview["toml"].encode()).instruments) == 9
    assert not (sources / "instruments.toml").exists()


def test_grouped_header_overrides_preserve_every_chunk_first_sample(sources, tmp_path):
    folder = sources / "cast-a"
    folder.mkdir()
    for chunk in range(20):
        (folder / f"chunk-{chunk:02d}.csv").write_text(("timestamp,value\n" if chunk == 0 else "\n") + f"2026-01-02T00:00:00.000000001Z,{chunk}\n")
    labels = [path.relative_to(sources).as_posix() for path in sorted(folder.iterdir())]
    request = draft(sources, labels)
    assert len(request.streams) == 1 and request.streams[0].stream_key == "cast-a.records"
    preview = preview_configuration(sources, request)
    assert preview["validation"]["valid"], preview
    save_configuration(sources, save_request(preview))
    archive = Archive.create(tmp_path / "chunks", sources / "instruments.toml")
    with archive.writer() as writer:
        for mapping in preview["mappings"]:
            writer.ingest(mapping["stream"], sources / mapping["path"], retain_original=True,
                          has_header=mapping["has_header"], skip_blank_lines=mapping["skip_blank_lines"])
        writer.seal()
    records = archive.records()
    assert len(records) == 20 and all(record["parsing_status"] == "ok" for record in records)
    assert {row["value"] for row in archive.observations("cast-a.value")} == set(range(20))
    assert all(record["source_provenance"]["ordinal"] == 2 for record in records)
    assert len({record["source_provenance"]["source_name"] for record in records}) == 20
    assert archive.validate()["valid"]


def test_folder_groups_split_distinct_headers_and_do_not_guess_ambiguous_headerless_identity(sources):
    folder = sources / "mixed"
    folder.mkdir()
    (folder / "temperature.csv").write_text("timestamp,temperature\n2026-01-02T00:00:00Z,1\n")
    (folder / "pressure.csv").write_text("timestamp,pressure\n2026-01-02T00:00:00Z,2\n")
    (folder / "unknown.csv").write_text("2026-01-02T00:00:00Z,3\n")
    labels = [path.relative_to(sources).as_posix() for path in folder.iterdir()]
    result = probe_sources(sources, labels)
    assert len(result["streams"]) == 3
    assert {stream["instrument_key"] for stream in result["streams"]} == {"mixed"}
    assert len({stream["stream_key"] for stream in result["streams"]}) == 3
    unknown = next(stream for stream in result["streams"] if "mixed/unknown.csv" in stream["sources"])
    assert unknown["fields"][0]["name"] == "column_1"
    assert any("Multiple folder headers" in warning for warning in unknown["warnings"])
    assert sorted(path for stream in result["streams"] for path in stream["sources"]) == sorted(labels)


def test_headerless_folder_groups_merge_numeric_evidence_without_losing_large_integers(sources):
    folder = sources / "anonymous"
    folder.mkdir()
    (folder / "one.csv").write_text("1,9007199254740993\n")
    (folder / "two.csv").write_text("1.5,2.5\n")
    result = probe_sources(sources, ["anonymous/one.csv", "anonymous/two.csv"])
    assert len(result["streams"]) == 1
    fields = result["streams"][0]["fields"]
    assert fields[0]["value_type"] == "float64" and fields[1]["value_type"] == "text"
    assert fields[1]["examples"][0] == "9007199254740993"
    preview = preview_configuration(sources, PreviewRequest(deployment_name="Anonymous", streams=result["streams"]))
    assert preview["validation"]["valid"], preview


def test_grouped_input_bounds_and_duplicate_source_options_are_rejected(sources):
    from icyseas_ias.explorer_config import ProbeRequest
    assert len(ProbeRequest(sources=[f"chunk-{index}.csv" for index in range(1000)]).sources) == 1000
    with pytest.raises(ValueError):
        ProbeRequest(sources=[f"chunk-{index}.csv" for index in range(1001)])
    request = draft(sources)
    request.streams[0].sources = ["sensor.csv", "sensor.csv"]
    assert not preview_configuration(sources, request)["validation"]["valid"]


def test_available_operator_576_file_deployment_can_be_probed_and_previewed_read_only():
    root = Path(__file__).resolve().parents[1] / ".ias-explorer/imports"
    deployment = root / "SKQ202210S-Transect8"
    if not deployment.exists():
        pytest.skip("Optional local operator source deployment is unavailable")
    labels = sorted(path.relative_to(root).as_posix() for path in deployment.rglob("*.csv"))
    if len(labels) != 576:
        pytest.skip("Optional source deployment differs from the reviewed 576-file fixture")
    signatures = {path: ((root / path).stat().st_size, (root / path).stat().st_mtime_ns) for path in labels}
    probe = probe_sources(root, labels)
    assert len(probe["streams"]) == 9
    for stream in probe["streams"]:
        assert stream["timestamp_format"] == "none" and stream["timestamp_field"] in {"Time", "Timestamp"}
        # This is an explicit test scenario, never an inference or persisted edit.
        stream["timestamp_format"] = "labview"
        stream["timestamp_utc_offset_seconds"] = 0
    preview = preview_configuration(root, PreviewRequest(deployment_name="Read-only verification", streams=probe["streams"]))
    assert preview["validation"]["valid"], preview["validation"]["errors"]
    assert len(preview["mappings"]) == 576 and len(parse_config(preview["toml"].encode()).streams()) == 9
    assert signatures == {path: ((root / path).stat().st_size, (root / path).stat().st_mtime_ns) for path in labels}
