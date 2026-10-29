"""Batch transactions preserve raw bytes, causal QC, and rebuildable statistics."""
from pathlib import Path

import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.timeutil import format_ns, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
BASE = parse_ns("2026-01-02T00:00:00Z")


def row(i):
    return f"{format_ns(BASE + i * 1_000_000_000)},2000,34,10\n".encode()


def make_archive(tmp_path, name="archive"):
    return Archive.create(tmp_path / name, EXAMPLE)


def test_batch_defers_visibility_and_publishes_once_without_rescanning(tmp_path, monkeypatch):
    archive = make_archive(tmp_path)
    scans, publications = [], []
    scan, publish = storage.segment_info, storage.update_catalog

    def track_scan(*args, **kwargs):
        scans.append(args[1])
        return scan(*args, **kwargs)

    def track_publish(*args, **kwargs):
        publications.append(args[1])
        return publish(*args, **kwargs)

    monkeypatch.setattr(storage, "segment_info", track_scan)
    monkeypatch.setattr(storage, "update_catalog", track_publish)
    with archive.writer() as writer:
        with writer.batch():
            for i in range(100):
                writer.append("ctd.01.csv", row(i), receive_time_ns=BASE + i)
            path = storage.segment_paths(archive.root)[0]
            with storage.connect_read(path) as db:
                assert db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
            assert publications == []
        assert len(scans) == 1  # Empty segment initialization only.
        assert len(publications) == 1
        with storage.connect_read(archive.root / "catalog.sqlite") as db:
            info = dict(db.execute("SELECT * FROM segments").fetchone())
        assert info["record_count"] == 100
        assert info["sample_count"] == 300
        assert info["min_event_time_ns"] == BASE
        assert info["max_event_time_ns"] == BASE + 99 * 1_000_000_000
        assert info["min_receive_time_ns"] == BASE
        assert info["max_receive_time_ns"] == BASE + 99
    assert archive.records("ctd.01.csv")[0]["native_payload"] == row(0)
    storage.rebuild_index(archive.root)
    assert archive.validate()["valid"]


def test_failed_batch_rolls_back_pending_rows_and_restores_qc_on_reopen(tmp_path):
    archive = make_archive(tmp_path)
    with archive.writer() as writer:
        writer.append("ctd.01.csv", row(0))
        with pytest.raises(ValueError, match="Acquisition"):
            with writer.batch():
                writer.append("ctd.01.csv", row(1))
                writer.append("ctd.01.csv", row(2), acquisition_time_ns=0)
        assert writer.closed
    assert len(archive.records("ctd.01.csv")) == 1
    with archive.writer() as writer:
        with writer.batch():
            for i in range(1, 4):
                writer.append("ctd.01.csv", row(i))
        writer.seal()
    observations = archive.observations("ctd.01.temperature")
    assert len(observations) == 4
    assert observations[-1]["qc_results"]["flatline"]["flag"] == 2
    assert [r["acquisition_number"] for r in archive.records("ctd.01.csv")] == [1, 2, 3, 4]
    assert archive.validate()["valid"]


def test_batch_rotation_and_restart_preserve_single_append_qc(tmp_path):
    archives = [make_archive(tmp_path, name) for name in ("single", "batch")]
    for archive, batched in zip(archives, (False, True)):
        with archive.writer(segment_seconds=1) as writer:
            if batched:
                with writer.batch():
                    for i in range(4):
                        writer.append("ctd.01.csv", row(i), acquisition_time_ns=BASE + i * 1_000_000_000)
            else:
                for i in range(4):
                    writer.append("ctd.01.csv", row(i), acquisition_time_ns=BASE + i * 1_000_000_000)
        with archive.writer(segment_seconds=1) as writer:
            with writer.batch():
                writer.append("ctd.01.csv", row(4), acquisition_time_ns=BASE + 4 * 1_000_000_000)
            writer.seal()
        assert len(storage.segment_paths(archive.root)) == 5
        assert archive.validate()["valid"]
    results = [[(r["value"], r["qc"], r["qc_results"])
                for r in archive.observations("ctd.01.temperature")]
               for archive in archives]
    assert results[0] == results[1]


def test_failure_retains_committed_rotated_segments(tmp_path):
    archive = make_archive(tmp_path)
    with archive.writer(segment_seconds=1) as writer:
        with pytest.raises(RuntimeError, match="cancelled"):
            with writer.batch():
                for i in range(3):
                    writer.append("ctd.01.csv", row(i), acquisition_time_ns=BASE + i * 1_000_000_000)
                raise RuntimeError("cancelled")
    # Rotation committed records 0 and 1. The current segment rolls back 2.
    assert [r["native_payload"] for r in archive.records("ctd.01.csv")] == [row(0), row(1)]
    assert archive.validate()["valid"]


def test_batch_refreshes_configuration_once_at_each_boundary(tmp_path):
    archive = make_archive(tmp_path)
    with archive.writer() as writer:
        with writer.batch():
            writer.append("ctd.01.csv", row(0))
            config = archive.root / "instruments.toml"
            config.write_bytes(config.read_bytes().replace(b"coefficients = [0.01, -5.0]", b"coefficients = [0.01, -4.0]"))
            writer.append("ctd.01.csv", row(1))
        with writer.batch():
            writer.append("ctd.01.csv", row(2))
        writer.seal()
    assert [r["value"] for r in archive.observations("ctd.01.temperature")] == [15, 15, 16]
    assert archive.validate()["valid"]


def test_batch_rejects_nesting(tmp_path):
    archive = make_archive(tmp_path)
    with archive.writer() as writer:
        with pytest.raises(ValueError, match="Nested"):
            with writer.batch():
                writer.append("ctd.01.csv", row(0))
                with writer.batch():
                    pass
        assert writer.closed
    assert archive.records("ctd.01.csv") == []


def test_pending_pages_trigger_size_rotation_inside_batch(tmp_path):
    archive = make_archive(tmp_path)
    with archive.writer(max_segment_bytes=80_000) as writer:
        with writer.batch():
            for i in range(300):
                writer.append("ctd.01.csv", row(i))
        writer.seal()
    assert len(storage.segment_paths(archive.root)) > 1
    assert len(archive.records("ctd.01.csv")) == 300
    assert archive.validate()["valid"]


def test_batch_error_discards_pending_rows_from_every_stream(tmp_path):
    archive = make_archive(tmp_path)
    with archive.writer() as writer:
        with pytest.raises(RuntimeError):
            with writer.batch():
                writer.append("ctd.01.csv", row(0))
                writer.append("ctd.02.csv", row(0))
                raise RuntimeError("cancelled import")
    assert archive.records("ctd.01.csv") == []
    assert archive.records("ctd.02.csv") == []
    assert archive.validate()["valid"]
