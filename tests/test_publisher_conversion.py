"""Publisher builds establish preservation independently of physical storage."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.dpi_registry import PUBLISHERS
from icyseas_telemetry.publisher_conversion import (
    _source_ns, build_publishers, publisher_status, reconcile_publishers,
)
from icyseas_telemetry.publisher_preflight import preflight_publishers


@pytest.fixture
def publisher_source(tmp_path):
    source = tmp_path / "cruise" / "publishers"
    ctd = source / "CTD 1 Publisher"
    ctd.mkdir(parents=True)
    header = PUBLISHERS[ctd.name].header.encode() + b"\r\n"
    # Equal times with different values expose record/value association errors.
    first = b"2082844800.000000001,12,2,3,4,5,6\r\n"
    second = first.replace(b",12,", b",13,")
    (ctd / "001.csv").write_bytes(header + first + second)
    (ctd / "002.csv").write_bytes(b"\r\n2082844801.000000002,14,2,3,4,5,6\r\n")
    incl = source / "Inclinometer Publisher"
    incl.mkdir()
    (incl / "variant.csv").write_bytes(PUBLISHERS[incl.name].header.encode() + b"\r\n" +
        b"2082844802.000000003,001,02,03,04,05,06,07,5B,62\r\n")
    camera = source / "Basler Camera"
    camera.mkdir()
    (camera / "events.csv").write_bytes(b'**** START LOGGER ****{"status":true,"code":2}')
    (source / ".instrument-notes").write_bytes(b"Ancillary exact bytes\x00\xff")
    return source


def test_publisher_compact_build_retains_all_and_reconciles(publisher_source, tmp_path):
    report = preflight_publishers(publisher_source, time_reference="labview-system")
    assert report["ready"], report["errors"]
    output = tmp_path / "build"
    phases = []
    result = build_publishers(publisher_source, output, preflight=report, batch_size=1,
                              callback=lambda event: phases.append(event["phase"]))
    assert result["status"] == "complete" and result["records"] == 4
    assert result["samples"] == 27
    assert result["validation"]["valid"] and result["reconciliation"]["passed"]
    assert phases[-3:] == ["validating", "reconciling", "complete"]
    archive = Archive.open(output / "archive")
    assert archive.config.archive.version == "0.2.0"
    with storage.connect_read(storage.segment_paths(archive.root)[0]) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='compact_channels'").fetchone()
    assert [row["event_time_ns"] for row in archive.records("ctd.01.samples")] == [1, 1, 1_000_000_002]
    assert archive.observations("inclinometer.01.positional10.field_2")[0]["value"] == "001"
    manifest = json.loads((archive.root / "sources_manifest.json").read_text())
    assert len(manifest["files"]) == 5
    for entry in manifest["files"]:
        assert storage.digest_file(archive.root / entry["retained_path"]) == entry["sha256"]
    assert publisher_status(output)["status"] == "complete"
    assert build_publishers(publisher_source, output, resume=True)["status"] == "complete"
    assert publisher_status(output)["status"] == "complete"


def test_publisher_parquet_reconciliation_and_corruption(publisher_source, tmp_path):
    pytest.importorskip("pyarrow")
    output = tmp_path / "build"
    build_publishers(publisher_source, output, time_reference="labview-system")
    archive = Archive.open(output / "archive")
    sealed = tmp_path / "parquet"
    archive.compact(sealed, segment_format="parquet", retention="source-reference")
    result = reconcile_publishers(publisher_source, output, archive_root=sealed)
    assert result["passed"], result["errors"]
    assert result["ancillary_files_verified"] == 2
    # The archive remains structurally consistent while duplicate-time channel
    # values are swapped between acquisitions. Reconciliation must catch it.
    path = next(p for p in storage.segment_paths(archive.root) if p.parent.name == "ctd.01.samples")
    with sqlite3.connect(path) as db:
        prefix = db.execute("SELECT channel_id FROM compact_channels WHERE channel_key='ctd.01.temperature'").fetchone()[0]
        rows = db.execute(f"SELECT record_id,c{prefix}_native FROM records ORDER BY record_id LIMIT 2").fetchall()
        with db:
            for index, (record_id, _) in enumerate(rows):
                db.execute(f"UPDATE records SET c{prefix}_native=? WHERE record_id=?", (rows[1-index][1], record_id))
    Path(str(path) + ".sha256").write_text(storage.digest_file(path) + "\n")
    storage.update_catalog(archive.root, path)
    result = reconcile_publishers(publisher_source, output)
    assert result["archive_validation"]["valid"]
    assert not result["passed"]
    assert not result["streams"]["ctd.01.samples"]["checks"]["every_typed_value_channel_and_qc"]


def test_interruption_resume_and_source_binding(publisher_source, tmp_path):
    output = tmp_path / "build"
    def stop(event):
        if event.get("committed_records", 0) >= 1:
            raise KeyboardInterrupt("controlled interruption")
    with pytest.raises(KeyboardInterrupt):
        build_publishers(publisher_source, output, time_reference="labview-system", batch_size=1, callback=stop)
    assert publisher_status(output)["status"] == "interrupted"
    result = build_publishers(publisher_source, output, resume=True, batch_size=2)
    assert result["status"] == "complete" and result["records"] == 4
    assert result["reconciliation"]["passed"]
    original = publisher_source / "CTD 1 Publisher/001.csv"
    original.write_bytes(original.read_bytes().replace(b",12,", b",15,"))
    with pytest.raises(ValueError, match="Source changed"):
        build_publishers(publisher_source, output, resume=True)


def test_unresolved_time_and_modified_preflight_are_explicit(publisher_source, tmp_path):
    report = preflight_publishers(publisher_source)
    output = tmp_path / "unresolved"
    result = build_publishers(publisher_source, output, preflight=report)
    assert result["reconciliation"]["passed"] and not result["gps_correction_applied"]
    assert all(row["event_time_ns"] is None for row in Archive.open(output / "archive").records())
    report["files"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="binding changed"):
        build_publishers(publisher_source, tmp_path / "modified", preflight=report)
    assert not (tmp_path / "modified/archive").exists()


def test_positional_profile_preserves_unknown_missing_spellings(publisher_source, tmp_path):
    variant = publisher_source / "Inclinometer Publisher/variant.csv"
    with variant.open("ab") as handle:
        handle.write(b"2082844803.000000004,,NA,NaN,004,5,6,7,8,9\r\n")
    output = tmp_path / "positional"
    result = build_publishers(publisher_source, output, time_reference="labview-system")
    assert result["reconciliation"]["passed"]
    archive = Archive.open(output / "archive")
    for index, value in [(2, ""), (3, "NA"), (4, "NaN"), (5, "004")]:
        assert archive.observations(f"inclinometer.01.positional10.field_{index}")[-1]["value"] == value


def test_reconciliation_reads_legacy_layout_with_bound_profiles(publisher_source, tmp_path, monkeypatch):
    # Exercise the same source/profile contract through the read-compatible
    # legacy physical representation without exposing a new legacy default.
    original = Archive.create
    def legacy_create(cls, root, configuration, *, storage_layout=None):
        return original(root, configuration, storage_layout="legacy")
    with monkeypatch.context() as context:
        context.setattr(Archive, "create", classmethod(legacy_create))
        result = build_publishers(publisher_source, tmp_path / "legacy", time_reference="labview-system")
    assert result["reconciliation"]["passed"], result["reconciliation"]["errors"]


def test_completed_resume_refuses_missing_or_changed_archive(publisher_source, tmp_path):
    output = tmp_path / "complete"
    build_publishers(publisher_source, output)
    state_before = (output / "state.json").read_bytes()
    original = output / "archive/sources_manifest.json"
    original.write_text(original.read_text() + " ")
    with pytest.raises(ValueError, match="archive bytes"):
        build_publishers(publisher_source, output, resume=True)
    assert (output / "state.json").read_bytes() == state_before
    import shutil
    shutil.rmtree(output / "archive")
    with pytest.raises(ValueError, match="archive is missing"):
        build_publishers(publisher_source, output, resume=True)
    assert (output / "state.json").read_bytes() == state_before


def test_reconciliation_detects_ancillary_change_and_missing_source(publisher_source, tmp_path):
    output = tmp_path / "complete"
    build_publishers(publisher_source, output)
    archive = output / "archive"
    manifest = json.loads((archive / "sources_manifest.json").read_text())
    entry = next(item for item in manifest["files"] if item["original_relative_path"] == ".instrument-notes")
    (archive / entry["retained_path"]).write_bytes(b"changed ancillary bytes")
    result = reconcile_publishers(publisher_source, output)
    assert not result["passed"] and any("Retained source hash/size mismatch" in error for error in result["errors"])
    (publisher_source / "CTD 1 Publisher/001.csv").unlink()
    result = reconcile_publishers(publisher_source, output)
    assert not result["passed"] and any("membership changed" in error for error in result["errors"])


def test_all_missing_csv_cells_are_acquisitions_not_framing(publisher_source, tmp_path):
    original = publisher_source / "CTD 1 Publisher/002.csv"
    with original.open("ab") as handle:
        handle.write(b',,,,,,\r\n"",,,,,,\r\n')
    output = tmp_path / "all-missing"
    result = build_publishers(publisher_source, output, time_reference="labview-system")
    assert result["records"] == 6 and result["reconciliation"]["passed"]
    archive = Archive.open(output / "archive")
    observations = archive.observations("ctd.01.temperature")
    assert sum(item["value"] is None and item["qc"] == 9 for item in observations) == 2
    assert sum(row["event_time_ns"] is None for row in archive.records("ctd.01.samples")) == 2


def test_interrupted_archive_initialization_is_recoverable(publisher_source, tmp_path, monkeypatch):
    output = tmp_path / "initialization"
    def interrupted_create(cls, root, configuration, *, storage_layout=None):
        root = Path(root)
        root.mkdir()
        (root / "revisions").mkdir()
        (root / "instruments.toml").write_bytes(Path(configuration).read_bytes()[:17])
        raise KeyboardInterrupt("interrupted setup")
    with monkeypatch.context() as context:
        context.setattr(Archive, "create", classmethod(interrupted_create))
        with pytest.raises(KeyboardInterrupt):
            build_publishers(publisher_source, output)
    before = publisher_status(output)
    assert before["status"] == "interrupted" and before["phase"] == "preflight"
    assert before["owner_pid"] and before["run_id"]
    result = build_publishers(publisher_source, output, resume=True)
    assert result["status"] == "complete" and result["reconciliation"]["passed"]
    assert result["run_id"] != before["run_id"]
    assert len(list(output.glob(".archive-initialization-recovery-*"))) == 1


def test_status_reports_dead_process_without_mutating_receipt(publisher_source, tmp_path, monkeypatch):
    output = tmp_path / "dead-owner"
    def interrupted(event):
        if event["phase"] == "importing":
            raise KeyboardInterrupt("stop before import")
    with pytest.raises(KeyboardInterrupt):
        build_publishers(publisher_source, output, callback=interrupted)
    state_file = output / "state.json"
    state = json.loads(state_file.read_text())
    state["status"] = "importing"
    state_file.write_text(json.dumps(state))
    before = state_file.read_bytes()
    def missing_process(pid, signal):
        raise ProcessLookupError()
    monkeypatch.setattr("icyseas_telemetry.publisher_conversion.os.kill", missing_process)
    result = publisher_status(output)
    assert result["status"] == "interrupted" and result["owner_process_present"] is False
    assert state_file.read_bytes() == before


@pytest.mark.parametrize("mutation", ["acquisition_number", "parsing_status", "timestamp_basis", "diagnostics"])
def test_rejected_record_metadata_is_reconciled(tmp_path, mutation):
    source = tmp_path / "source"
    publisher = source / "AD1216 Publisher"
    publisher.mkdir(parents=True)
    (publisher / "rejected.csv").write_bytes(PUBLISHERS[publisher.name].header.encode() + b"\n" +
                                            b"2082844800,1,2,3,4,AA,BB\n")
    output = tmp_path / "build"
    result = build_publishers(source, output, time_reference="labview-system")
    assert result["records"] == 1 and result["samples"] == 0
    archive = Archive.open(output / "archive")
    path = storage.segment_paths(archive.root)[0]
    with sqlite3.connect(path) as db, db:
        if mutation == "acquisition_number":
            db.execute("UPDATE records SET acquisition_number=99")
        else:
            for identity, payload in db.execute("SELECT dictionary_id,payload FROM compact_dictionary WHERE kind='record'").fetchall():
                metadata = json.loads(payload)
                metadata[mutation] = {"parsing_status": "ok", "timestamp_basis": "GPS", "diagnostics": "[]"}[mutation]
                db.execute("UPDATE compact_dictionary SET payload=? WHERE dictionary_id=?", (json.dumps(metadata), identity))
    Path(str(path) + ".sha256").write_text(storage.digest_file(path) + "\n")
    storage.update_catalog(archive.root, path)
    result = reconcile_publishers(source, output)
    assert result["archive_validation"]["valid"]
    assert not result["passed"]
    assert not result["streams"]["ad1216.01.samples"]["checks"]["record_identity_clock_status_and_diagnostics"]


@pytest.mark.parametrize("phase", ["preflight", "importing", "sealing", "reconciling"])
@pytest.mark.parametrize("operation", ["resume", "reconcile"])
def test_overlapping_operation_cannot_change_running_assessment(publisher_source, tmp_path, phase, operation):
    output = tmp_path / "exclusive"
    attempted = False
    def contender(event):
        nonlocal attempted
        if attempted or event["phase"] != phase:
            return
        attempted = True
        files = [output / name for name in ("state.json", "preflight.json", "instruments.toml",
                 "import.json", "import.json.inputs.json", "conversion.json", "reconciliation.json")]
        before = {file: file.read_bytes() if file.exists() else None for file in files}
        code = '''
import sys
from icyseas_telemetry.publisher_conversion import build_publishers, reconcile_publishers
try:
    if sys.argv[3] == "resume":
        build_publishers(sys.argv[1], sys.argv[2], resume=True)
    else:
        reconcile_publishers(sys.argv[1], sys.argv[2])
except ValueError as exc:
    assert "already running" in str(exc), str(exc)
else:
    raise AssertionError("Contender acquired the running build")
'''
        process = subprocess.run([sys.executable, "-c", code, str(publisher_source), str(output), operation],
                                 text=True, capture_output=True, timeout=20)
        assert process.returncode == 0, process.stdout + process.stderr
        assert {file: file.read_bytes() if file.exists() else None for file in files} == before
    result = build_publishers(publisher_source, output, time_reference="labview-system", callback=contender)
    assert attempted and result["status"] == "complete"
    assert result["records"] == 4 and result["reconciliation"]["passed"]
    assert publisher_status(output)["status"] == "complete"
    assert build_publishers(publisher_source, output, resume=True)["status"] == "complete"


def test_build_lock_rejects_symlinks_and_releases_after_process_death(publisher_source, tmp_path):
    output = tmp_path / "locked"
    lock = tmp_path / ".locked.publisher-build.lock"
    external = tmp_path / "external"
    external.write_bytes(b"untouched")
    lock.symlink_to(external)
    with pytest.raises(ValueError, match="lock must not be a symlink"):
        build_publishers(publisher_source, output)
    assert not output.exists() and external.read_bytes() == b"untouched"
    lock.unlink()
    code = '''
import os,sys
from pathlib import Path
from icyseas_telemetry.publisher_conversion import _PublisherBuildLock
lock = _PublisherBuildLock(Path(sys.argv[1]))
os._exit(0)
'''
    process = subprocess.run([sys.executable, "-c", code, str(output)], timeout=20)
    assert process.returncode == 0
    result = build_publishers(publisher_source, output)
    assert result["status"] == "complete"


@pytest.mark.parametrize("token,expected", [
    ("2082844800.000000001", 1), ("2082844800", 0),
    ("2082844799.999999999", -1), ("2.082844800000000001e9", 1),
])
def test_independent_source_timestamp_oracle(token, expected):
    assert _source_ns(token) == expected


@pytest.mark.parametrize("token", ["NaN", "Infinity", "1e9999", "2082844800.0000000001"])
def test_oracle_rejects_invalid_or_subnanosecond_time(token):
    with pytest.raises(ValueError):
        _source_ns(token)
