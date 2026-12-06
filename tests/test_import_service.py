"""Source-bound imports recover durable prefixes rather than trusting progress."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.import_service import ImportSource, import_files
from icyseas_telemetry.ingestion import ArchiveWriter

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
HEADER = b"timestamp,temperature_count,salinity,pressure\r\n"
STREAM = "ctd.01.csv"


def payload(index):
    return f"2026-01-02T00:00:{index:02d}.000000001Z,{2000 + index},34,12\r\n".encode()


def setup(tmp_path, *, layout="compact", count=7):
    archive = Archive.create(tmp_path / "archive", EXAMPLE, storage_layout=layout)
    original = tmp_path / "input.csv"
    original.write_bytes(HEADER + b"".join(payload(i) for i in range(count)))
    source = ImportSource(original, STREAM, "publisher/input.csv")
    return archive, source, tmp_path / "import.json"


@pytest.mark.parametrize("layout", ["compact", "legacy"])
def test_committed_batches_source_binding_and_completed_resume(tmp_path, layout):
    archive, source, journal = setup(tmp_path, layout=layout)
    events = []
    result = import_files(archive, [source], journal_path=journal, batch_size=3, callback=events.append)
    assert result["records"] == result["committed_records"] == 7
    assert result["parsed_records"] == 7 and result["rejected_records"] == 0
    assert [e["committed_records"] for e in events if e.get("source_records") in {3, 6}] == [3, 6]
    records = archive.records(STREAM)
    assert [r["native_payload"] for r in records] == [payload(i) for i in range(7)]
    assert [r["source_provenance"]["ordinal"] for r in records] == list(range(2, 9))
    assert all(r["source_provenance"]["source_relative_path"] == "publisher/input.csv" for r in records)
    assert all(r["source_provenance"]["import_id"] == result["import_id"] for r in records)
    assert json.loads(journal.read_text())["state"] == "complete"
    assert journal.stat().st_size < 4096  # Immutable source binding is not rewritten per batch.
    hashes = {p: storage.digest_file(p) for p in storage.segment_paths(archive.root)}
    resumed = import_files(archive, [source], journal_path=journal, resume=True, batch_size=2)
    assert resumed["records"] == 7 and resumed["new_records"] == 0
    assert resumed["parsed_records"] == 7
    assert hashes == {p: storage.digest_file(p) for p in storage.segment_paths(archive.root)}


def test_resume_rebuilds_committed_progress_after_callback_failure(tmp_path):
    archive, source, journal = setup(tmp_path)

    def stop(event):
        if event["committed_records"] == 3:
            raise KeyboardInterrupt("interrupted after commit")

    with pytest.raises(KeyboardInterrupt):
        import_files(archive, [source], journal_path=journal, batch_size=3, callback=stop)
    assert len(archive.records(STREAM)) == 3
    stale = json.loads(journal.read_text())
    stale["committed_records"] = stale["record_count"] = 0
    journal.write_text(json.dumps(stale))
    result = import_files(archive, [source], journal_path=journal, batch_size=2, resume=True)
    assert result["new_records"] == 4
    assert [r["native_payload"] for r in archive.records(STREAM)] == [payload(i) for i in range(7)]


def test_resume_accounts_for_rotation_commit_before_batch_checkpoint(tmp_path, monkeypatch):
    archive, source, journal = setup(tmp_path)
    append = ArchiveWriter.append
    calls = 0

    def fail(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise RuntimeError("process stopped in batch")
        return append(self, *args, **kwargs)

    monkeypatch.setattr(ArchiveWriter, "append", fail)
    with pytest.raises(RuntimeError, match="stopped"):
        import_files(archive, [source], journal_path=journal, batch_size=7,
                     writer_options={"max_segment_bytes": 1})
    assert json.loads(journal.read_text())["committed_records"] == 0
    # Starting each new segment committed its predecessor, while the final
    # active segment was rolled back when the writer context closed.
    assert len(archive.records(STREAM)) == 2
    sealed = {p: storage.digest_file(p) for p in storage.segment_paths(archive.root)
              if storage.segment_info(archive.root, p)["sealed"]}
    monkeypatch.setattr(ArchiveWriter, "append", append)
    result = import_files(archive, [source], journal_path=journal, resume=True, batch_size=2)
    assert result["new_records"] == 5
    assert [r["native_payload"] for r in archive.records(STREAM)] == [payload(i) for i in range(7)]
    assert sealed == {p: storage.digest_file(p) for p in sealed}


@pytest.mark.parametrize("stop_at", ["batch", "rotation"])
def test_abrupt_process_exit_recovers_wal_and_progress(tmp_path, stop_at):
    archive, source, journal = setup(tmp_path)
    code = '''
import os, sys
from icyseas_telemetry import Archive
from icyseas_telemetry.import_service import ImportSource, import_files
from icyseas_telemetry.ingestion import ArchiveWriter
archive = Archive.open(sys.argv[1])
source = ImportSource(sys.argv[2], "ctd.01.csv", "publisher/input.csv")
stage = sys.argv[4]
def callback(event):
    if stage == "batch" and event["committed_records"] == 3:
        os._exit(17)
original = ArchiveWriter.append
calls = 0
def append(self, *args, **kwargs):
    global calls
    result = original(self, *args, **kwargs)
    calls += 1
    if stage == "rotation" and calls == 3:
        os._exit(17)
    return result
ArchiveWriter.append = append
import_files(archive, [source], journal_path=sys.argv[3], batch_size=3 if stage == "batch" else 7,
             callback=callback, writer_options={"max_segment_bytes": 1} if stage == "rotation" else {})
'''
    process = subprocess.run([sys.executable, "-c", code, str(archive.root), str(source.path),
                              str(journal), stop_at], capture_output=True, text=True)
    assert process.returncode == 17, process.stderr
    assert json.loads(journal.read_text())["state"] == "importing"
    result = import_files(archive, [source], journal_path=journal, resume=True, batch_size=2)
    assert result["records"] == 7 and result["validation"]["valid"]
    assert [r["native_payload"] for r in archive.records(STREAM)] == [payload(i) for i in range(7)]


@pytest.mark.parametrize("change", ["source", "config", "framing", "profile"])
def test_resume_rejects_changed_binding(tmp_path, change):
    archive, source, journal = setup(tmp_path)
    import_files(archive, [source], journal_path=journal, batch_size=3)
    if change == "source":
        Path(source.path).write_bytes(HEADER + payload(8))
    elif change == "config":
        config = archive.root / "instruments.toml"
        config.write_bytes(config.read_bytes() + b"\n# changed revision\n")
    elif change == "framing":
        source = ImportSource(source.path, STREAM, source.source_relative_path, has_header=False)
    else:
        source = ImportSource(source.path, STREAM, source.source_relative_path, profile_id="different")
    before = {p: storage.digest_file(p) for p in storage.segment_paths(archive.root)}
    with pytest.raises(ValueError, match="changed"):
        import_files(archive, [source], journal_path=journal, resume=True)
    assert before == {p: storage.digest_file(p) for p in before}


def test_multiline_physical_ordinals_repeated_headers_and_independent_paths(tmp_path):
    archive = Archive.create(tmp_path / "archive", EXAMPLE, storage_layout="compact")
    one, two = tmp_path / "one/input.csv", tmp_path / "two/input.csv"
    one.parent.mkdir(); two.parent.mkdir()
    multiline = payload(1).replace(b",34,", b',"34\r\n",')
    content = HEADER + b"\r\n" + multiline + HEADER + payload(2)
    one.write_bytes(content); two.write_bytes(content)
    sources = [ImportSource(path, STREAM, label, has_header=False, skip_blank_lines=True,
                            exact_headers=(tuple(HEADER.decode().strip().split(",")),),
                            physical_line_ordinals=True)
               for path, label in [(one, "one/input.csv"), (two, "two/input.csv")]]
    result = import_files(archive, sources, batch_size=1)
    assert result["records"] == 4
    rows = archive.records(STREAM)
    assert sorted((r["source_provenance"]["source_relative_path"], r["source_provenance"]["ordinal"])
                  for r in rows) == [("one/input.csv", 3), ("one/input.csv", 6),
                                     ("two/input.csv", 3), ("two/input.csv", 6)]
    assert len(list((archive.root / "sources").iterdir())) == 1
    assert import_files(archive, sources, batch_size=1, resume=True)["new_records"] == 0


def test_mismatched_first_header_remains_invalid_and_field_counts_are_separate(tmp_path):
    archive, source, journal = setup(tmp_path, count=0)
    Path(source.path).write_bytes(b"wrong,heading,names,here\r\n" + payload(0).replace(b",34,", b",NA,")
                                 + payload(1).replace(b",2001,", b",bad,"))
    result = import_files(archive, [source], journal_path=journal)
    assert result["records"] == 3
    assert result["parsed_records"] == 2 and result["rejected_records"] == 1
    assert result["invalid_fields"] == 1 and result["missing_fields"] == 2
    assert archive.records(STREAM)[0]["parsing_status"] == "invalid"
    resumed = import_files(archive, [source], journal_path=journal, resume=True)
    assert {key: result[key] for key in ("parsed_records", "rejected_records", "invalid_fields", "missing_fields")} == {
        key: resumed[key] for key in ("parsed_records", "rejected_records", "invalid_fields", "missing_fields")}


def test_corrupted_durable_prefix_is_rejected_before_any_more_rows(tmp_path):
    import sqlite3
    archive, source, journal = setup(tmp_path)

    def stop(event):
        if event["committed_records"] == 3:
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        import_files(archive, [source], journal_path=journal, batch_size=3, callback=stop)
    path = storage.segment_paths(archive.root)[0]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE records SET native_payload=? WHERE record_id=2", (payload(6),))
    with pytest.raises(ValueError, match="contiguous prefix"):
        import_files(archive, [source], journal_path=journal, resume=True)
    assert len(archive.records(STREAM)) == 3


def test_writer_ingest_automatically_batches_without_nested_contexts(tmp_path, monkeypatch):
    archive, source, _ = setup(tmp_path, count=7)
    calls = []
    update = storage.update_catalog

    def track(*args, **kwargs):
        calls.append(args)
        return update(*args, **kwargs)

    monkeypatch.setattr(storage, "update_catalog", track)
    with archive.writer() as writer:
        before = len(calls)
        result = writer.ingest(STREAM, source.path, batch_size=3)
        assert result["records"] == 7
        assert len(calls) - before == 3
        with writer.batch():
            assert writer.ingest(STREAM, source.path, batch_size=2)["records"] == 7
    assert len(archive.records(STREAM)) == 14


def test_journal_through_symlinked_parent_cannot_alias_selected_source(tmp_path, monkeypatch):
    archive, source, _ = setup(tmp_path)
    alias = tmp_path / "source-alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    journal = alias / Path(source.path).name
    before = storage.digest_file(Path(source.path))

    def writer_must_not_open(*args, **kwargs):
        raise AssertionError("Source guards must run before opening an archive writer")

    monkeypatch.setattr(archive, "writer", writer_must_not_open)
    with pytest.raises(ValueError, match="journal destination aliases a selected source"):
        import_files(archive, [source], journal_path=journal)
    assert storage.digest_file(Path(source.path)) == before


@pytest.mark.parametrize("suffix", [".pending", ".inputs.json", ".inputs.json.pending"])
def test_journal_companion_cannot_be_a_selected_source(tmp_path, monkeypatch, suffix):
    archive, source, journal = setup(tmp_path)
    companion = journal.with_name(journal.name + suffix)
    Path(source.path).rename(companion)
    source = ImportSource(companion, STREAM, "publisher/input.csv")
    before = storage.digest_file(companion)

    def writer_must_not_open(*args, **kwargs):
        raise AssertionError("Source guards must run before opening an archive writer")

    monkeypatch.setattr(archive, "writer", writer_must_not_open)
    with pytest.raises(ValueError, match="journal destination aliases a selected source"):
        import_files(archive, [source], journal_path=journal)
    assert storage.digest_file(companion) == before


@pytest.mark.parametrize("suffix", ["", ".pending", ".inputs.json", ".inputs.json.pending"])
def test_journal_destinations_cannot_hardlink_selected_source(tmp_path, monkeypatch, suffix):
    archive, source, journal = setup(tmp_path)
    destination = journal.with_name(journal.name + suffix)
    destination.hardlink_to(source.path)
    before = storage.digest_file(Path(source.path))

    def writer_must_not_open(*args, **kwargs):
        raise AssertionError("Source guards must run before opening an archive writer")

    monkeypatch.setattr(archive, "writer", writer_must_not_open)
    with pytest.raises(ValueError, match="journal destination aliases a selected source"):
        import_files(archive, [source], journal_path=journal)
    assert storage.digest_file(Path(source.path)) == before
    assert storage.digest_file(destination) == before


def test_same_source_can_map_to_distinct_streams_and_resume_without_duplication(tmp_path):
    from icyseas_telemetry.dpi_registry import build_configuration

    configuration = tmp_path / "publishers.toml"
    configuration.write_text(build_configuration(
        deployment_name="shared-source-mapping", labview_utc_offset_seconds=0,
        publisher_directories=["CTD 1 Publisher", "CTD 2 Publisher"],
    ))
    archive = Archive.create(tmp_path / "archive", configuration, storage_layout="compact")
    original = tmp_path / "shared.csv"
    raw = (b"2082844800.000000001,12,2,3,4,5,6\r\n"
           b"2082844801.000000002,13,2,3,4,5,6\r\n")
    original.write_bytes(raw)
    digest = storage.digest_file(original)
    selections = [ImportSource(original, f"ctd.{number:02d}.samples", "publisher/shared.csv")
                  for number in (1, 2)]
    journal = tmp_path / "import.json"
    result = import_files(archive, selections, journal_path=journal, batch_size=1)
    assert result["records"] == 4 and result["parsed_records"] == 4
    assert result["completed_sources"] == 2
    for number in (1, 2):
        records = archive.records(f"ctd.{number:02d}.samples")
        assert len(records) == 2
        assert b"".join(row["native_payload"] for row in records) == raw
        assert {row["source_provenance"]["import_source_index"] for row in records} == {number - 1}
        assert {row["source_provenance"]["source_relative_path"] for row in records} == {"publisher/shared.csv"}
        assert [row["value"] for row in archive.observations(f"ctd.{number:02d}.temperature")] == [12, 13]
    assert len(list((archive.root / "sources").iterdir())) == 1
    assert import_files(archive, selections, journal_path=journal, resume=True)["new_records"] == 0
    assert len(archive.records()) == 4
    assert storage.digest_file(original) == digest


def test_identical_source_stream_pair_is_rejected_before_import(tmp_path):
    archive, source, journal = setup(tmp_path)
    with pytest.raises(ValueError, match="Source/stream pair selected more than once"):
        import_files(archive, [source, source], journal_path=journal)
    assert not journal.exists()
    assert not storage.segment_paths(archive.root)
