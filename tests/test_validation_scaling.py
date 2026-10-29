"""Bulk validation retains corruption checks without per-sample SQL queries."""
from contextlib import closing
from pathlib import Path
import sqlite3

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.timeutil import format_ns, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
BASE = parse_ns("2026-01-02T00:00:00Z")


def payload(i):
    return f"{format_ns(BASE + i * 1_000_000_000)},2000,34,10\n"


def test_bulk_validation_hashes_and_resolves_each_retained_source_once(tmp_path, monkeypatch):
    archive = Archive.create(tmp_path / "archive", EXAMPLE)
    source = tmp_path / "measurements.csv"
    source.write_text("timestamp,temperature_count,salinity,pressure\n"
                      + "".join(payload(i) for i in range(1_000)))
    with archive.writer() as writer:
        with writer.batch():
            imported = writer.ingest("ctd.01.csv", source, retain_original=True)
        writer.seal()
    resolutions, hashes = [], []
    safe_path, digest_file = storage.safe_path, storage.digest_file

    def counted_path(root, relative):
        if str(relative).startswith("sources/"):
            resolutions.append(str(relative))
        return safe_path(root, relative)

    def counted_hash(path):
        if path.parent.name == "sources":
            hashes.append(path)
        return digest_file(path)

    monkeypatch.setattr(storage, "safe_path", counted_path)
    monkeypatch.setattr(storage, "digest_file", counted_hash)
    assert archive.validate()["valid"]
    assert resolutions == [imported["retained_path"]]
    assert len(hashes) == 1


def test_bulk_sample_join_still_finds_independent_scientific_corruption(tmp_path):
    archive = Archive.create(tmp_path / "archive", EXAMPLE)
    with archive.writer() as writer:
        with writer.batch():
            for i in range(300):
                writer.append("ctd.01.csv", payload(i))
    path = storage.segment_paths(archive.root)[0]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM qc_results WHERE sample_id=1")
        db.execute("UPDATE samples SET qc=9 WHERE sample_id=2")
        db.execute("UPDATE samples SET event_time_ns=event_time_ns+1 WHERE sample_id=3")
        db.execute("UPDATE records SET parsing_status='invalid' WHERE record_id=2")
        db.execute("UPDATE samples SET channel_key='ctd.02.temperature' WHERE sample_id=7")
    result = archive.validate()
    assert not result["valid"]
    for message in ("missing individual QC", "QC differs", "timestamp differs",
                    "invalid source record", "sample channel absent"):
        assert any(message in error for error in result["errors"]), message


def test_cross_segment_acquisition_overlap_is_detected_without_record_id_set(tmp_path):
    archive = Archive.create(tmp_path / "archive", EXAMPLE)
    with archive.writer(segment_seconds=1) as writer:
        with writer.batch():
            for i in range(3):
                writer.append("ctd.01.csv", payload(i), acquisition_time_ns=BASE + i * 1_000_000_000)
    path = storage.segment_paths(archive.root)[-1]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE records SET acquisition_number=1")
    result = archive.validate()
    assert not result["valid"]
    assert any("duplicate or overlapping acquisition" in error for error in result["errors"])
