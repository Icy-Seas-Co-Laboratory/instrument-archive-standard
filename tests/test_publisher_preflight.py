"""Small synthetic fixtures preserve the observed publisher export structures.

No full cruise records or redistribution-restricted sensor measurements are
embedded. The exact decimal tokens exercise source representation, not accuracy.
"""
from copy import deepcopy
import hashlib
from pathlib import Path
import shutil

import pytest

from icyseas_telemetry.config import parse_config
from icyseas_telemetry.dpi_registry import PUBLISHERS, build_configuration as legacy_configuration
from icyseas_telemetry.parsers import make_parser
from icyseas_telemetry.publisher_preflight import (
    preflight_publishers, report_binding, summarize_preflight, verify_preflight,
)
from icyseas_telemetry.publisher_profiles import (
    DECIMAL_FLOWMETER, POSITIONAL_FLUOROMETER_HEADER, POSITIONAL_INCLINOMETER,
    build_configuration, get_profile,
)
from icyseas_telemetry.timeutil import labview_ns

TOKEN = "3740446904.66475105"
CTD = "CTD 1 Publisher"
INCL = "Inclinometer Publisher"
GPS = "GPS Publisher"


def write_source(root: Path, publisher: str, name: str, payload: bytes) -> Path:
    path = root / publisher / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def header(publisher: str) -> bytes:
    return PUBLISHERS[publisher].header.encode() + b"\r\n"


def test_complete_preflight_inherits_verified_rollover_and_accounts_ancillary(tmp_path):
    source = tmp_path / "SKQJ22" / "publishers"
    first = header(CTD) + f"{TOKEN},1,2,3,4,5,6\r\n".encode()
    later = b"\r\n" + f"3740446905.66475105,2,3,4,5,6,7\r\n".encode()
    write_source(source, CTD, "001.csv", first)
    write_source(source, CTD, "002.csv", later)
    write_source(source, CTD, "003.csv", header(CTD))
    logger = write_source(source, "Basler Camera", "camera.csv", b'**** START LOGGER ****{"unframed":"json"}')
    hidden = write_source(source, CTD, ".notes", b"do not silently omit hidden source")
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    result = preflight_publishers(source, "labview-system")
    assert result["ready"], result["errors"]
    assert result["deployment_name"] == "SKQJ22"
    assert result["totals"]["files"] == 5
    assert result["totals"]["records"] == result["totals"]["parsed_records"] == 2
    assert result["totals"]["headers"] == 2 and result["totals"]["blanks"] == 1
    assert result["totals"]["ancillary_files"] == 2
    assert next(item for item in result["files"] if item["path"].endswith("002.csv"))["header_evidence"]
    assert result["clock"]["gps_correction_applied"] is False
    cfg = parse_config(result["configuration"].encode())
    assert cfg.archive.version == "0.2.0"
    assert cfg.archive.metadata["normalized_time_status"] == "system_UTC_representation_unsynchronized"
    assert cfg.streams()["ctd.01.samples"].parser.timestamp_utc_offset_seconds == 0
    for item in result["files"]:
        assert hashlib.sha256((source / item["path"]).read_bytes()).hexdigest() == item["sha256"]
    verify_preflight(result, source)
    assert preflight_publishers(source, "labview-system")["binding_sha256"] == result["binding_sha256"]
    assert {p: p.read_bytes() for p in before} == before
    assert logger.read_bytes() and hidden.read_bytes()
    assert "no GPS correction" in summarize_preflight(result)


def test_positional_inclinometer_keeps_fields_without_shifting_or_inventing_units(tmp_path):
    source = tmp_path / "SKQS22" / "publishers"
    ordinary = f"{TOKEN},1,2,3,4,5,6,5B,5B\r\n".encode()
    variant = f'{TOKEN},001,1.000000000000001,NA,4,5,6,28,5B,62\r\n'.encode()
    write_source(source, INCL, "ordinary.csv", header(INCL) + ordinary)
    write_source(source, INCL, "variant.csv", header(INCL) + variant)
    result = preflight_publishers(source, "labview-system")
    assert result["ready"], result["errors"]
    items = {item["path"]: item for item in result["files"]}
    item = items[INCL + "/variant.csv"]
    assert item["profile_id"] == POSITIONAL_INCLINOMETER.id
    assert item["framing"]["exact_headers"] == [PUBLISHERS[INCL].header.split(",")]
    cfg = parse_config(result["configuration"].encode())
    assert len(cfg.instruments) == 1 and len(cfg.instruments[0].streams) == 2
    stream = cfg.streams()[POSITIONAL_INCLINOMETER.stream_key]
    assert stream.parser.integrity_equal_fields is None
    assert all(c.units is None and c.value_type == "text" and c.calibration is None for c in stream.channels)
    parsed = make_parser(stream.parser).parse(variant)
    assert parsed.valid and parsed.event_time_ns == labview_ns(TOKEN)
    assert parsed.fields["field_2"] == "001"
    assert parsed.fields["field_3"] == "1.000000000000001"
    assert parsed.fields["field_4"] == "NA"
    assert parsed.fields["field_9"] == "5B" and parsed.fields["field_10"] == "62"
    assert len(stream.channels) == 9
    verify_preflight(result, source)
    # Existing compatibility materialization is deliberately unchanged.
    assert parse_config(legacy_configuration(publisher_directories=[INCL]).encode()).archive.version == "0.1.0"


def test_unknown_heading_and_unrecognized_width_block_before_build(tmp_path):
    source = tmp_path / "source"
    write_source(source, CTD, "bad_heading.csv", b"Time,Wrong,A,B,C,D,E\r\n" + f"{TOKEN},1,2,3,4,5,6\r\n".encode())
    write_source(source, CTD, "valid.csv", header(CTD) + f"{TOKEN},1,2,3,4,5,6\r\n".encode())
    write_source(source, CTD, "short.csv", f"{TOKEN},1,2\r\n".encode())
    result = preflight_publishers(source)
    assert not result["ready"]
    assert any("Unreviewed publisher header" in e for e in result["errors"])
    assert any("unsupported data widths" in e for e in result["errors"])
    assert result["totals"]["schema_mismatch_rows"] == 1
    assert result["totals"]["records"] == 3


def test_headerless_source_requires_heading_evidence_in_its_own_directory(tmp_path):
    source = tmp_path / "source"
    write_source(source, CTD, "headerless.csv", f"{TOKEN},1,2,3,4,5,6\n".encode())
    result = preflight_publishers(source)
    assert not result["ready"]
    assert any("schema evidence" in e for e in result["errors"])


def test_ancillary_requires_explicit_disposition_for_unknown_csv(tmp_path):
    source = tmp_path / "source"
    write_source(source, CTD, "valid.csv", header(CTD) + f"{TOKEN},1,2,3,4,5,6\n".encode())
    write_source(source, "New Publisher", "unknown.csv", f"{TOKEN},1,2\n".encode())
    blocked = preflight_publishers(source)
    assert not blocked["ready"] and blocked["totals"]["unresolved_files"] == 1
    retained = preflight_publishers(source, retain_only=["New Publisher/unknown.csv"])
    assert retained["ready"] and retained["totals"]["ancillary_files"] == 1
    verify_preflight(retained, source)
    for invalid in ["../outside", "/absolute", "New Publisher/../unknown.csv"]:
        with pytest.raises(ValueError, match="relative POSIX"):
            preflight_publishers(source, retain_only=[invalid])


def test_parser_acceptance_missing_invalid_checksum_and_unknown_time_are_separate(tmp_path):
    source = tmp_path / "source"
    payload = header(CTD) + (
        f"{TOKEN},1,,bad,4,5,6\r\n"
        "bad-time,1,2,3,4,5,6\r\n"
    ).encode()
    write_source(source, CTD, "ctd.csv", payload)
    write_source(source, INCL, "incl.csv", header(INCL) + f"{TOKEN},1,2,3,4,5,6,5B,62\r\n".encode())
    result = preflight_publishers(source)
    assert result["ready"], result["errors"]
    totals = result["totals"]
    assert totals["records"] == totals["parsed_records"] + totals["rejected_records"] == 3
    assert totals["parsed_records"] == 2 and totals["rejected_records"] == 1
    assert totals["invalid_fields"] == totals["missing_fields"] == 1
    assert totals["integrity_failures"] == totals["invalid_timestamps"] == 1
    assert totals["untimed_records"] == 3
    cfg = parse_config(result["configuration"].encode())
    assert all(stream.parser.timestamp_utc_offset_seconds is None for stream in cfg.streams().values())
    assert result["clock"]["synchronization_status"] == "unverified_not_GPS_corrected"


def test_gps_frozen_reference_is_diagnostic_not_a_preservation_block(tmp_path):
    source = tmp_path / "source"
    rows = [f"{3740446904 + i}.00000001,GPGGA,050143.47,1234,N,12345,W,2,9,1,1,M,1,M,1,seconds,0001,51\r\n" for i in range(8)]
    write_source(source, GPS, "gps.csv", header(GPS) + "".join(rows).encode())
    result = preflight_publishers(source, "labview-system")
    assert result["ready"]
    assert result["totals"]["gps_frozen_reference_rows"] == 8
    assert result["gps_frozen_diagnostic_threshold_ns"] == 5_000_000_000
    assert any("Frozen exported GGA" in warning for warning in result["warnings"])
    assert result["clock"]["gps_correction_applied"] is False


def test_report_binding_and_source_mutation_refuse_resume(tmp_path):
    source = tmp_path / "source"
    path = write_source(source, CTD, "valid.csv", header(CTD) + f"{TOKEN},1,2,3,4,5,6\n".encode())
    result = preflight_publishers(source, "labview-system")
    changed = deepcopy(result)
    changed["files"][0]["profile_id"] = POSITIONAL_INCLINOMETER.id
    with pytest.raises(ValueError, match="binding changed"):
        verify_preflight(changed, source)
    changed["binding_sha256"] = report_binding(changed)
    with pytest.raises(ValueError, match="Noncanonical"):
        verify_preflight(changed, source)
    path.write_bytes(path.read_bytes().replace(b",1,", b",2,"))
    with pytest.raises(ValueError, match="Source changed"):
        verify_preflight(result, source)


def test_deployment_identity_is_distinct_for_two_publishers_roots_and_relocatable(tmp_path):
    configs = []
    for cruise in ["SKQJ22", "SKQS22"]:
        root = tmp_path / cruise / "publishers"
        write_source(root, CTD, "valid.csv", header(CTD) + f"{TOKEN},1,2,3,4,5,6\n".encode())
        result = preflight_publishers(root)
        configs.append(parse_config(result["configuration"].encode()))
        moved = tmp_path / "relocated" / cruise / "publishers"
        shutil.copytree(root, moved)
        assert preflight_publishers(moved)["configuration"] == result["configuration"]
    assert configs[0].archive.deployment_uuid != configs[1].archive.deployment_uuid


def test_symlinks_are_reported_and_never_read_as_source_files(tmp_path):
    source = tmp_path / "source"
    write_source(source, CTD, "valid.csv", header(CTD) + f"{TOKEN},1,2,3,4,5,6\n".encode())
    outside = tmp_path / "outside.csv"
    outside.write_text("do not follow")
    (source / "linked.csv").symlink_to(outside)
    result = preflight_publishers(source)
    assert not result["ready"]
    assert any("ordinary file" in e for e in result["errors"])
    assert all(item["path"] != "linked.csv" for item in result["files"])
    with pytest.raises(ValueError, match="symlink"):
        alias = tmp_path / "alias"
        alias.symlink_to(source, target_is_directory=True)
        preflight_publishers(alias)


def test_repeated_verified_headers_remain_framing_not_acquisitions(tmp_path):
    source = tmp_path / "source"
    write_source(source, CTD, "repeated.csv", (header(CTD) + f"{TOKEN},1,2,3,4,5,6\n".encode()) * 20)
    result = preflight_publishers(source, "labview-utc")
    assert result["ready"]
    assert result["totals"]["headers"] == result["totals"]["records"] == 20
    assert result["totals"]["duplicate_adjacent"] == 19
    assert len(result["files"][0]["headers"]) == 1


def test_fluorometer_conflicting_header_has_separate_positional_profile(tmp_path):
    source = tmp_path / "source"
    publisher = "Fluorometer 2 Publisher"
    write_source(source, publisher, "ordinary.csv", header(publisher) + f"{TOKEN},470,1,532,2,650,3\r\n".encode())
    write_source(source, publisher, "early.csv", header("Fluorometer 1 Publisher") + f"{TOKEN},695,0001,460,NA,680,NaN\r\n".encode())
    report = preflight_publishers(source, "labview-system")
    assert report["ready"], report["errors"]
    early = next(item for item in report["files"] if item["path"].endswith("early.csv"))
    assert early["profile_id"] == POSITIONAL_FLUOROMETER_HEADER.id
    assert early["framing"]["exact_headers"] == [PUBLISHERS["Fluorometer 1 Publisher"].header.split(",")]
    config = parse_config(report["configuration"].encode())
    stream = config.streams()[early["stream_key"]]
    assert all(channel.value_type == "text" and channel.units is None for channel in stream.channels)
    assert stream.parser.missing_values == []
    assert config.streams()["fluorometer.02.samples"].channels[0].value_type == "int64"
    verify_preflight(report, source)


def test_flowmeter_fractional_export_selects_declared_decimal_profile(tmp_path):
    source = tmp_path / "source"
    publisher = "Flowmeter Publisher"
    write_source(source, publisher, "integer.csv", header(publisher) + f"{TOKEN},-00100,00090\r\n".encode())
    write_source(source, publisher, "decimal.csv", header(publisher) + (
        f"{TOKEN},1,2\r\n3740446905.66475105,924.28460488873315500,1047.22966757044560000\r\n"
        "3740446906.66475105,bad,4\r\n").encode())
    report = preflight_publishers(source, "labview-system")
    assert report["ready"], report["errors"]
    decimal = next(item for item in report["files"] if item["path"].endswith("decimal.csv"))
    assert decimal["profile_id"] == DECIMAL_FLOWMETER.id
    assert decimal["counts"]["invalid_fields"] == 1
    config = parse_config(report["configuration"].encode())
    stream = config.streams()[DECIMAL_FLOWMETER.stream_key]
    assert all(channel.value_type == "float64" and channel.units is None for channel in stream.channels)
    assert config.streams()["flowmeter.01.samples"].channels[0].value_type == "int64"
    verify_preflight(report, source)


def test_empty_csv_cells_remain_acquisitions_instead_of_blank_framing(tmp_path):
    source = tmp_path / "source"
    write_source(source, CTD, "missing.csv", header(CTD) + b'\r\n,,,,,,\r\n"",,,,,,\r\n')
    result = preflight_publishers(source, "labview-system")
    assert result["ready"], result["errors"]
    assert result["totals"]["headers"] == result["totals"]["blanks"] == 1
    assert result["totals"]["records"] == result["totals"]["parsed_records"] == 2
    assert result["totals"]["missing_timestamps"] == result["totals"]["untimed_records"] == 2
    assert result["totals"]["samples"] == result["totals"]["missing_fields"] == 12


def test_same_width_rollovers_follow_the_preceding_reviewed_heading(tmp_path):
    source = tmp_path / "source"
    publisher = "Fluorometer 2 Publisher"
    row = f"{TOKEN},470,1,532,2,650,3\r\n".encode()
    # Identical numeric content cannot reveal which publisher schema applies.
    write_source(source, publisher, "001.csv", header(publisher) + row)
    write_source(source, publisher, "002.csv", b"\r\n" + row)
    write_source(source, publisher, "003.csv", header("Fluorometer 1 Publisher") + row)
    write_source(source, publisher, "004.csv", b"\r\n" + row)
    write_source(source, publisher, "005.csv", header(publisher) + row)
    write_source(source, publisher, "006.csv", b"\r\n" + row)
    report = preflight_publishers(source, "labview-system")
    assert report["ready"], report["errors"]
    items = {Path(item["path"]).name: item for item in report["files"]}
    assert items["002.csv"]["profile_id"] == "dpi.fluorometer.02.v1"
    assert items["004.csv"]["profile_id"] == POSITIONAL_FLUOROMETER_HEADER.id
    assert items["006.csv"]["profile_id"] == "dpi.fluorometer.02.v1"
    assert items["004.csv"]["header_evidence"] == [{"path": publisher + "/003.csv", "line": 1}]
    assert items["006.csv"]["header_evidence"] == [{"path": publisher + "/005.csv", "line": 1}]
    assert items["004.csv"]["counts"]["invalid_fields"] == 0
    verify_preflight(report, source)
    # Earlier correct saved reports lack the new optional context annotation.
    saved = deepcopy(report)
    for item in saved["files"]:
        item.pop("header_selection", None)
    saved["binding_sha256"] = report_binding(saved)
    verify_preflight(saved, source)
    assert build_configuration(saved) == report["configuration"]


def test_future_heading_does_not_assign_semantics_to_an_earlier_rollover(tmp_path):
    source = tmp_path / "source"
    publisher = "Fluorometer 2 Publisher"
    row = f"{TOKEN},470,1,532,2,650,3\r\n".encode()
    write_source(source, publisher, "001.csv", b"\r\n" + row)
    write_source(source, publisher, "002.csv", header("Fluorometer 1 Publisher") + row)
    report = preflight_publishers(source, "labview-system")
    assert not report["ready"]
    first = report["files"][0]
    assert first["classification"] == "unresolved" and first["profile_id"] is None
    assert any("unambiguous reviewed heading/profile context" in error for error in first["errors"])


@pytest.mark.parametrize("retain_conflict", [False, True])
def test_conflicting_or_uninterpreted_heading_clears_rollover_context(tmp_path, retain_conflict):
    source = tmp_path / "source"
    publisher = "Fluorometer 2 Publisher"
    row = f"{TOKEN},470,1,532,2,650,3\r\n".encode()
    write_source(source, publisher, "001.csv", header(publisher) + row)
    write_source(source, publisher, "002.csv", header(publisher) + header("Fluorometer 1 Publisher") + row)
    write_source(source, publisher, "003.csv", b"\r\n" + row)
    retained = [publisher + "/002.csv"] if retain_conflict else []
    report = preflight_publishers(source, "labview-system", retain_only=retained)
    assert not report["ready"]
    last = next(item for item in report["files"] if item["path"].endswith("003.csv"))
    assert last["classification"] == "unresolved" and last["profile_id"] is None


@pytest.mark.parametrize("tokens", [("1.0000", "2.0"), ("1e0", "2E+0"), ("1.", "+.5")])
def test_finite_decimal_notation_is_a_format_witness_even_for_integer_values(tmp_path, tokens):
    source = tmp_path / "source"
    publisher = "Flowmeter Publisher"
    write_source(source, publisher, "decimal.csv", header(publisher) + f"{TOKEN},{tokens[0]},{tokens[1]}\r\n".encode())
    report = preflight_publishers(source, "labview-system")
    assert report["ready"], report["errors"]
    item = report["files"][0]
    assert item["profile_id"] == DECIMAL_FLOWMETER.id
    assert item["counts"]["invalid_fields"] == 0
    assert item["profile_format_witness"] == {"line": 2, "source_position": 2, "native_token": tokens[0]}
    verify_preflight(report, source)


def test_nonfinite_and_invalid_flow_tokens_do_not_establish_a_decimal_layout(tmp_path):
    source = tmp_path / "source"
    publisher = "Flowmeter Publisher"
    write_source(source, publisher, "invalid.csv", header(publisher) + f"{TOKEN},Infinity,broken\r\n".encode())
    report = preflight_publishers(source, "labview-system")
    assert report["ready"]
    assert report["files"][0]["profile_id"] == "dpi.flowmeter.01.v1"
    assert report["totals"]["invalid_fields"] == 2
