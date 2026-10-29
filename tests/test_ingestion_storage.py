"""Scientific ingestion, portable SQLite segments, and recovery integration."""

import base64
import hashlib
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import sys

import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry import storage
from icyseas_telemetry.timeutil import format_ns, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
BASE = parse_ns("2026-01-02T00:00:00Z")


@pytest.fixture
def archive(tmp_path):
    return Archive.create(tmp_path / "deployment", EXAMPLE)


def ctd(time_ns=BASE, count=2000):
    return f"{format_ns(time_ns)},{count},34.5,12.25\n".encode()


def nmea(body):
    checksum = 0
    for char in body:
        checksum ^= ord(char)
    return f"${body}*{checksum:02X}\r\n".encode()


def test_file_and_append_share_pipeline_preserve_provenance_and_calibration(archive, tmp_path):
    source = tmp_path / "historical.csv"
    payload = ctd()
    source.write_bytes(b"timestamp,temperature_count,salinity,pressure\n" + payload)
    with archive.writer() as writer:
        imported = writer.ingest("ctd.01.csv", source, retain_original=True)
        writer.append("ctd.02.csv", payload, receive_time_ns=BASE + 123,
                      source_sequence=45, source_timestamp="original envelope time")
    first = archive.observations("ctd.01.temperature")[0]
    second = archive.observations("ctd.02.temperature")[0]
    assert first["native_value"] == second["native_value"] == 2000
    assert first["value"] == 15.0
    assert second["value"] == 28.0
    assert first["calibration_revision"] == "illustrative-2026-01"
    assert first["processing_version"] == storage.VERSION
    assert first["qc_results"]["rate_of_change"]["flag"] == 2
    record = archive.records("ctd.01.csv")[0]
    assert record["native_payload"] == payload
    assert record["source_provenance"]["ordinal"] == 2
    assert record["source_provenance"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert (archive.root / imported["retained_path"]).read_bytes() == source.read_bytes()
    live = archive.records("ctd.02.csv")[0]
    assert live["receive_time_ns"] == BASE + 123
    assert live["event_time_ns"] == BASE
    assert live["source_sequence"] == 45


def test_duplicate_out_of_order_and_half_open_time_queries(archive):
    with archive.writer() as writer:
        for time_ns in [BASE + 2_000_000_000, BASE, BASE, BASE + 1_000_000_000]:
            writer.append("ctd.01.csv", ctd(time_ns), receive_time_ns=time_ns + 10)
    rows = archive.records("ctd.01.csv", start=BASE, end=BASE + 1_000_000_000)
    assert len(rows) == 2
    assert len({r["acquisition_number"] for r in rows}) == 2
    assert [r["acquisition_number"] for r in archive.records("ctd.01.csv")] == [2, 3, 4, 1]
    assert len(archive.records("ctd.01.csv", start=BASE + 10, end=BASE + 11, time_basis="receive")) == 2
    assert len(archive.observations("ctd.01.temperature")) == 4
    assert any("nonincreasing" in message for row in rows for message in row["diagnostics"])


def test_binary_roundtrip_sidecar_and_partial_record_preserved(archive, tmp_path):
    # Remove the illustrative internal timestamp declaration to exercise a
    # genuinely externally timestamped instrument without changing its fields.
    config = archive.root / "instruments.toml"
    config.write_text(config.read_text().replace('timestamp_field = "event_ns"\ntimestamp_unit = "ns"', ""))
    binary = tmp_path / "frames.bin"
    frame = struct.pack("<q62f", 0, *range(62))
    binary.write_bytes(frame + b"incomplete")
    sidecar = tmp_path / "times.csv"
    sidecar.write_text("ordinal,event_time\n1,2026-01-02T00:00:00.000000001Z\n")
    with archive.writer() as writer:
        writer.ingest("acs.01.binary", binary, retain_original=True, sidecar=sidecar)
        writer.seal()
    records = archive.records("acs.01.binary")
    valid = next(row for row in records if row["parsing_status"] == "ok")
    invalid = next(row for row in records if row["parsing_status"] == "invalid")
    assert valid["native_payload"] == frame and valid["event_time_ns"] == BASE + 1
    assert valid["timestamp_basis"] == "reconstructed"
    assert valid["source_provenance"]["timestamp_sidecar"]["source_name"] == sidecar.name
    assert invalid["native_payload"] == b"incomplete" and invalid["event_time_ns"] is None
    assert len(archive.observations("acs.01.spectrum")) == 1
    assert archive.observations("acs.01.spectrum")[0]["value"] == list(range(62))
    assert archive.validate()["valid"]


def test_live_base64_and_malformed_sources_remain_records(archive):
    binary = struct.pack("<q62f", BASE, *range(62))
    with archive.writer() as writer:
        writer.append_envelope({"stream": "acs.01.binary", "payload_base64": base64.b64encode(binary).decode()})
        writer.append("system.01.jsonl", b"not json")
        writer.append("ctd.01.csv", b"bad,framing")
        writer.append("gps.01.nmea", b"$GPRMC,broken*00")
    assert archive.records("acs.01.binary")[0]["native_payload"] == binary
    for stream in ("system.01.jsonl", "ctd.01.csv", "gps.01.nmea"):
        record = archive.records(stream)[0]
        assert record["parsing_status"] == "invalid"
        assert record["diagnostics"]
    assert archive.observations("system.01.message") == []
    assert archive.observations("ctd.01.temperature") == []


def test_qc_is_identical_across_segment_rotation_and_writer_restart(archive):
    with archive.writer(segment_seconds=1) as writer:
        for i in range(3):
            writer.append("ctd.01.csv", ctd(BASE + i * 1_000_000_000), acquisition_time_ns=BASE + i * 1_000_000_000)
    with archive.writer(segment_seconds=1) as writer:
        for i in range(3, 5):
            writer.append("ctd.01.csv", ctd(BASE + i * 1_000_000_000), acquisition_time_ns=BASE + i * 1_000_000_000)
        writer.seal()
    rows = archive.observations("ctd.01.temperature")
    assert rows[0]["qc"] == 2
    assert rows[-1]["qc_results"]["flatline"]["flag"] == 4
    assert rows[-1]["qc_results"]["rate_of_change"]["flag"] == 1
    assert rows[-1]["qc"] == 4
    assert len(storage.segment_paths(archive.root)) == 5
    assert archive.validate()["valid"]


def test_gross_range_rate_and_missing_failures_remain_stored(archive):
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd(BASE, 2000))
        writer.append("ctd.01.csv", ctd(BASE + 1_000_000_000, 10000))
        writer.append("ctd.01.csv", ctd(BASE + 2_000_000_000, "NA"))
    rows = archive.observations("ctd.01.temperature")
    assert [r["qc"] for r in rows] == [2, 4, 9]
    assert rows[1]["value"] == 95.0
    assert rows[1]["qc_results"]["gross_range"]["flag"] == 4
    assert rows[1]["qc_results"]["rate_of_change"]["flag"] == 4
    assert rows[2]["value"] is None


def test_bad_numeric_fields_diagnose_missing_and_continue_ingestion(archive):
    payload = b"2026-01-02T00:00:00Z,broken,not-a-number,1e999\n"
    with archive.writer() as writer:
        first = writer.append("ctd.01.csv", payload)
        writer.append("ctd.01.csv", ctd(BASE + 1_000_000_000))
    assert len(first["diagnostics"]) == 3
    for channel in ("ctd.01.temperature", "ctd.01.salinity", "ctd.01.pressure"):
        rows = archive.observations(channel)
        assert rows[0]["value"] is None
        assert rows[0]["qc"] == 9
        assert rows[1]["value"] is not None
    assert archive.records("ctd.01.csv")[0]["native_payload"] == payload


def test_gps_calendar_state_restored_on_restart_without_host_date(archive):
    gga = nmea("GNGGA,000000.000000001,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
    with archive.writer() as writer:
        writer.append("gps.01.nmea", gga)
        writer.append("gps.01.nmea", nmea("GPRMC,235959,A,4807.038,N,01131.000,E,1,359,010126,,,A"))
    with archive.writer() as writer:
        writer.append("gps.01.nmea", gga)
    records = sorted(archive.records("gps.01.nmea"), key=lambda r: r["acquisition_number"])
    assert records[0]["event_time_ns"] is None
    assert records[2]["event_time_ns"] == BASE + 1


def test_sealed_segments_are_portable_readonly_and_checksums_stable(archive, tmp_path):
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd())
        writer.seal()
    paths = storage.segment_paths(archive.root)
    hashes = {p.name: storage.digest_file(p) for p in paths}
    for path in paths:
        assert not Path(str(path) + "-wal").exists()
        with storage.connect_read(path) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert db.execute("SELECT sealed FROM segment_meta").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                db.execute("DELETE FROM records")
    copied = tmp_path / "copied elsewhere"
    shutil.copytree(archive.root, copied)
    shutil.rmtree(archive.root)
    moved = Archive.open(copied)
    assert moved.observations("ctd.01.temperature")[0]["value"] == 15
    assert moved.validate()["valid"]
    assert {p.name: storage.digest_file(p) for p in storage.segment_paths(copied)} == hashes


def test_configuration_revisions_seal_prior_segments_and_preserve_results(archive):
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd())
        active = archive.root / "instruments.toml"
        original = active.read_bytes()
        active.write_bytes(original.replace(b"coefficients = [0.01, -5.0]", b"coefficients = [0.01, -4.0]"))
        writer.append("ctd.01.csv", ctd(BASE + 1_000_000_000))
        writer.seal()
    rows = archive.observations("ctd.01.temperature")
    assert [r["value"] for r in rows] == [15, 16]
    assert len({r["config_digest"] for r in rows}) == 2
    for row in rows:
        revision = archive.root / "revisions" / f"{row['config_digest']}.toml"
        assert hashlib.sha256(revision.read_bytes()).hexdigest() == row["config_digest"]
    assert archive.validate()["valid"]


def test_identity_changes_rejected_before_reinterpreting_prior_data(archive):
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd())
        config = archive.root / "instruments.toml"
        config.write_text(config.read_text().replace('serial_number = "DEMO-CTD.01"', 'serial_number = "OTHER-DEVICE"'))
        with pytest.raises(ValueError, match="serial|identity|device"):
            writer.append("ctd.01.csv", ctd(BASE + 1))
    assert len(storage.segment_paths(archive.root)) == 1


def test_catalog_loss_rebuild_and_actual_late_event_bounds(archive):
    with archive.writer(segment_seconds=1) as writer:
        writer.append("ctd.01.csv", ctd(BASE + 10_000_000_000), acquisition_time_ns=BASE)
        writer.append("ctd.01.csv", ctd(BASE), acquisition_time_ns=BASE + 1_000_000_000)
        writer.seal()
    catalog = archive.root / "catalog.sqlite"
    catalog.unlink()
    assert archive.observations("ctd.01.temperature", start=BASE, end=BASE + 1)[0]["value"] == 15
    assert archive.rebuild_index() == 2
    with storage.connect_read(catalog) as db:
        assert db.execute("SELECT MIN(min_event_time_ns),MAX(max_event_time_ns) FROM segments").fetchone()[:] == (BASE, BASE + 10_000_000_000)
    assert len(archive.observations("ctd.01.temperature")) == 2
    assert archive.validate()["valid"]


def test_crash_uncommitted_write_loses_only_uncommitted_rows(archive):
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd())
    path = storage.segment_paths(archive.root)[0]
    program = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA journal_mode=WAL')
db.execute('BEGIN IMMEDIATE')
db.execute('UPDATE records SET native_payload=?', (b'uncommitted corruption',))
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", program, str(path)], check=True)
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd(BASE + 1_000_000_000))
        writer.seal()
    rows = archive.records("ctd.01.csv")
    assert len(rows) == 2
    assert rows[0]["native_payload"] == ctd()
    assert [row["acquisition_number"] for row in rows] == [1, 2]
    assert archive.validate()["valid"]


def test_corrupt_segment_and_revision_are_detected(archive):
    with archive.writer() as writer:
        writer.append("ctd.01.csv", ctd())
        writer.seal()
    path = storage.segment_paths(archive.root)[0]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE records SET diagnostics='[\"tampered\"]'")
    result = archive.validate()
    assert not result["valid"]
    assert any("checksum" in error for error in result["errors"])
    revision = next((archive.root / "revisions").glob("*.toml"))
    revision.write_bytes(revision.read_bytes() + b"\n# changed\n")
    assert any("digest" in error for error in archive.validate()["errors"])


def test_path_traversal_symlinks_and_simultaneous_writers_rejected(archive, tmp_path):
    for relative in ("../escape", "/tmp/absolute", "streams/../../escape"):
        with pytest.raises(ValueError):
            storage.safe_path(archive.root, relative)
    (archive.root / "outside").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        storage.safe_path(archive.root, "outside/escaped")
    with archive.writer():
        with pytest.raises(ValueError, match="writer"):
            archive.writer()


def test_csv_multiple_files_headers_and_quoted_newlines(archive, tmp_path):
    source = tmp_path / "source.csv"
    header = b"timestamp,temperature_count,salinity,pressure\r\n"
    multiline = ctd().replace(b"34.5", b'"34.5\n"')
    source.write_bytes(header + multiline)
    with archive.writer() as writer:
        assert writer.ingest("ctd.01.csv", source)["records"] == 1
        assert writer.ingest("ctd.01.csv", source)["records"] == 1
        # A malformed header remains a diagnosed record; it cannot become data.
        source.write_bytes(b"wrong,header,names,here\n" + ctd())
        assert writer.ingest("ctd.01.csv", source)["records"] == 2
    rows = archive.records("ctd.01.csv")
    assert len(rows) == 4
    assert sum(r["parsing_status"] == "invalid" for r in rows) == 1
    assert sum(r["native_payload"] == multiline for r in rows) == 2
    assert len(archive.observations("ctd.01.temperature")) == 3


def test_uint64_extremes_preserve_exact_scalar_types():
    encoded = storage.encode_value(2**64 - 1, "uint64")
    row = dict(zip(["value_type", "value_integer", "value_real", "value_text", "value_blob"], encoded))
    # SQLite cannot store upper-half uint64 in signed INTEGER; encoding must
    # select an exact representation accepted by a real SQLite transaction.
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE value_test (kind TEXT, integer_value INTEGER, real_value REAL, text_value TEXT, blob_value BLOB)")
        db.execute("INSERT INTO value_test VALUES (?,?,?,?,?)", encoded)
    assert storage.decode_value(row) == 2**64 - 1
