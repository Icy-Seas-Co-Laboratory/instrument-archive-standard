"""Failure paths must preserve scientific meaning as well as SQLite integrity."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.timeutil import parse_ns, format_ns

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
BASE = parse_ns("2026-01-02T00:00:00Z")


def row(i=0):
    return f"{format_ns(BASE + i * 1_000_000_000)},2000,34,10\n"


@pytest.fixture
def archive(tmp_path):
    result = Archive.create(tmp_path / "deployment", EXAMPLE)
    with result.writer() as writer:
        writer.append("ctd.01.csv", row())
    return result


def test_restart_completes_interrupted_finalization(archive):
    path = storage.segment_paths(archive.root)[0]
    # Simulate process exit after committing the seal marker but before the
    # journal transition, checksum sidecar, and catalog refresh.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE segment_meta SET sealed=1")
    assert not Path(str(path) + ".sha256").exists()
    archive.seal()
    assert archive.validate()["valid"]
    assert not Path(str(path) + "-wal").exists()
    assert Path(str(path) + ".sha256").read_text().strip() == storage.digest_file(path)


def test_missing_sidecar_recovers_published_checksum_without_mutating_segment(archive):
    archive.seal()
    path = storage.segment_paths(archive.root)[0]
    digest = storage.digest_file(path)
    Path(str(path) + ".sha256").unlink()
    archive.seal()
    assert storage.digest_file(path) == digest
    assert archive.validate()["valid"]


def test_missing_sidecar_does_not_accept_a_changed_finalized_segment(archive):
    archive.seal()
    path = storage.segment_paths(archive.root)[0]
    Path(str(path) + ".sha256").unlink()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE records SET diagnostics='[\"changed\"]'")
    with pytest.raises(ValueError, match="checksum"):
        archive.seal()


def test_validator_detects_primary_qc_and_timestamp_semantic_corruption(archive):
    path = storage.segment_paths(archive.root)[0]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE samples SET qc=4,event_time_ns=event_time_ns+1")
    result = archive.validate()
    assert not result["valid"]
    assert any("timestamp differs" in e for e in result["errors"])
    assert any("QC differs" in e for e in result["errors"])


def test_failed_append_closes_writer_and_reopens_from_committed_history(archive, monkeypatch):
    writer = archive.writer()
    original = storage.encode_value
    with monkeypatch.context() as patch:
        def failed_encode(*args):
            raise ValueError("simulated encoding failure after QC")
        patch.setattr(storage, "encode_value", failed_encode)
        with pytest.raises(ValueError, match="simulated"):
            writer.append("ctd.01.csv", row(1))
    assert writer.closed
    with pytest.raises(ValueError, match="closed"):
        writer.append("ctd.01.csv", row(1))
    assert storage.encode_value is original
    with archive.writer() as fresh:
        for i in range(1, 4):
            fresh.append("ctd.01.csv", row(i))
        fresh.seal()
    observations = archive.observations("ctd.01.temperature")
    assert len(observations) == 4
    assert observations[-1]["qc_results"]["flatline"]["flag"] == 2
    assert archive.validate()["valid"]


@pytest.mark.parametrize("column", ["value_blob", "native_blob"])
def test_validator_detects_corrupt_array_encoding(tmp_path, column):
    import struct
    archive = Archive.create(tmp_path / "deployment", EXAMPLE)
    with archive.writer() as writer:
        writer.append("acs.01.binary", struct.pack("<q62f", BASE, *range(62)))
    path = storage.segment_paths(archive.root)[0]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"UPDATE samples SET {column}=?", (b"x",))
    result = archive.validate()
    assert not result["valid"]
    assert result["errors"]


def test_cached_revision_cannot_silently_reinterpret_newly_changed_metadata(archive):
    archive.observations("ctd.01.temperature")
    revision = next((archive.root / "revisions").glob("*.toml"))
    revision.write_bytes(revision.read_bytes() + b"\n# tampered revision\n")
    with pytest.raises(ValueError, match="checksum"):
        archive.observations("ctd.01.temperature")


def test_missing_array_is_unusable_even_if_flag9_allowed():
    from icyseas_telemetry.interpolation import evaluate
    sample = {"event_time_ns": BASE, "value": [], "qc": 9}
    result = evaluate("array", BASE, {"method": "nearest", "allowed_qc_flags": [1, 2, 9]}, sample, None, units="count")
    assert result["value"] == []
    assert not result["usable"]
    assert result["reason"] == "missing_value"


def test_ambiguous_or_nonobject_envelopes_rejected(archive):
    with archive.writer() as writer:
        with pytest.raises(ValueError, match="exactly one"):
            writer.append_envelope({"stream": "ctd.01.csv", "payload": row(), "payload_base64": ""})
        with pytest.raises(ValueError, match="JSON object"):
            writer.append_envelope([])
        with pytest.raises(ValueError, match="provenance"):
            writer.append("ctd.01.csv", row(), provenance=["not", "an", "object"])


def test_retired_instruments_and_streams_remain_discoverable(archive):
    configuration = archive.root / "instruments.toml"
    original = configuration.read_text()
    first = original.index('[[instruments]]\nkey = "ctd.01"')
    second = original.index('[[instruments]]\nkey = "ctd.02"')
    configuration.write_text(original[:first] + original[second:])
    # Activate revision and seal prior segments without reprocessing them.
    archive.seal()
    retired = next(i for i in archive.instruments() if i["key"] == "ctd.01")
    assert not retired["active"]
    assert archive.records("ctd.01.csv")[0]["native_payload"] == row().encode()
    assert archive.observations("ctd.01.temperature")[0]["value"] == 15
    assert archive.at(BASE, ["ctd.01.temperature"])[0]["value"] == 15
    assert archive.validate()["valid"]
