"""Independent audit catches byte, provenance, value, and QC changes."""
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from icyseas_telemetry import storage
from icyseas_telemetry.dpi_convert import convert
from icyseas_telemetry.dpi_registry import PUBLISHERS
from icyseas_telemetry.storage_audit import diagnose_storage, validate_equivalence, verify_baseline_unchanged


@pytest.fixture
def audited(tmp_path):
    source = tmp_path / "source"
    publisher = source / "CTD 1 Publisher"
    publisher.mkdir(parents=True)
    first = (b"3741293410.40489101,12.4745000000000008,0.24257999999999999,-0.214,"
             b"-0.212527038,1.67700000000000005,1458.85699999999997\r\n")
    (publisher / "first.csv").write_bytes(PUBLISHERS[publisher.name].header.encode() + b"\r\n" + first + first)
    (publisher / "second.csv").write_bytes(b"\r\n" + first.replace(b"3741293410", b"3741293411"))
    (source / ".DS_Store").write_bytes(b"opaque metadata preserved exactly")
    baseline = tmp_path / "baseline-assessment"
    convert(source, baseline, time_reference="labview-utc", batch_size=2)
    output = tmp_path / "audit"
    diagnosis = diagnose_storage(source, baseline / "archive", output)
    candidate = tmp_path / "candidate"
    shutil.copytree(baseline / "archive", candidate)
    entries = []
    for file in diagnosis["source_files"]:
        retained = f"sources/{file['sha256']}-{Path(file['path']).name}"
        target = candidate / retained
        if not target.exists():
            shutil.copyfile(source / file["path"], target)
        entries.append({"original_relative_path": file["path"], "retained_path": retained,
                        "bytes": file["bytes"], "sha256": file["sha256"]})
    (candidate / "sources_manifest.json").write_text(json.dumps({"files": entries}))
    return source, baseline / "archive", candidate, output, diagnosis


def test_complete_diagnosis_and_streaming_equivalence(audited):
    source, baseline, candidate, output, diagnosis = audited
    assert diagnosis["source_bytes"] == sum(path.stat().st_size for path in source.rglob("*") if path.is_file())
    assert diagnosis["baseline_bytes"] == sum(path.stat().st_size for path in baseline.rglob("*") if path.is_file())
    assert diagnosis["counts"]["instrument_sampling_events"] == 3
    assert diagnosis["counts"]["channel_samples"] == 18
    assert diagnosis["counts"]["qc_results"] == 36
    assert diagnosis["counts"]["documented_unit_physical_channel_samples"] == 0
    assert diagnosis["source_copies"]["exact_original_copies"] == 2
    assert diagnosis["freelist_bytes"] == 0 and diagnosis["wal_bytes"] == 0
    assert "qc_results" in diagnosis["objects_bytes"]
    result = validate_equivalence(baseline, candidate, output)
    assert result["passed"], result["errors"]
    assert result["records_compared"] == 3 and result["samples_compared"] == 18
    assert result["source_reconstruction"]["files_checked"] == 3
    assert result["generic_queries_equal"]
    assert verify_baseline_unchanged(source, baseline, output)["passed"]


def test_equivalence_detects_qc_reason_and_numeric_change(audited):
    _, baseline, candidate, output, _ = audited
    segment = storage.segment_paths(candidate)[0]
    with sqlite3.connect(segment) as db:
        db.execute("UPDATE samples SET value_real=99 WHERE sample_id=1")
        db.execute("UPDATE qc_results SET reason='changed reason' WHERE sample_id=2 AND test_identifier='scientific_review'")
    result = validate_equivalence(baseline, candidate, output)
    assert not result["passed"]
    assert any(not segment["samples_equal"] for segment in result["segments"].values())


def test_reconstruction_and_snapshot_check_detect_missing_or_changed_files(audited):
    source, baseline, candidate, output, _ = audited
    manifest = json.loads((candidate / "sources_manifest.json").read_text())
    (candidate / manifest["files"][0]["retained_path"]).unlink()
    result = validate_equivalence(baseline, candidate, output)
    assert not result["passed"] and not result["source_reconstruction"]["passed"]
    (source / ".DS_Store").write_bytes(b"changed fixture")
    unchanged = verify_baseline_unchanged(source, baseline, output)
    assert not unchanged["passed"]
    assert "source" in unchanged["errors"][0]


def test_segment_proof_cache_requires_both_hashes_and_algorithm(audited, monkeypatch):
    from icyseas_telemetry import storage_audit
    _, baseline, candidate, output, _ = audited
    cache = output / "segment_evidence"
    first = validate_equivalence(baseline, candidate, output, segment_cache=cache)
    assert first["passed"]
    assert not next(iter(first["segments"].values()))["reused_sealed_segment_proof"]
    real_compare = storage_audit.compare_segment_equivalence
    calls = []
    def compare(*args):
        calls.append(args)
        return real_compare(*args)
    monkeypatch.setattr(storage_audit, "compare_segment_equivalence", compare)
    reused = validate_equivalence(baseline, candidate, output, segment_cache=cache)
    assert reused["passed"] and not calls
    assert next(iter(reused["segments"].values()))["reused_sealed_segment_proof"]
    proof_path = next(path for path in cache.glob("*.json"))
    proof = json.loads(proof_path.read_text())
    proof["algorithm"]["record_fields"] = ["incomplete"]
    proof_path.write_text(json.dumps(proof))
    checked = validate_equivalence(baseline, candidate, output, segment_cache=cache)
    assert checked["passed"] and len(calls) == 1
    segment = storage.segment_paths(candidate)[0]
    with sqlite3.connect(segment) as db:
        db.execute("UPDATE samples SET value_real=99 WHERE sample_id=1")
    changed = validate_equivalence(baseline, candidate, output, segment_cache=cache)
    assert not changed["passed"] and len(calls) == 2


def test_segment_proof_covers_all_rows_metadata_and_field_definitions(audited):
    from icyseas_telemetry.storage_audit import compare_segment_equivalence
    _, baseline, candidate, _, _ = audited
    before, after = storage.segment_paths(baseline)[0], storage.segment_paths(candidate)[0]
    proof = compare_segment_equivalence(before, candidate, after)
    assert proof["passed"]
    assert proof["baseline_records"]["rows"] == 3
    assert proof["baseline_samples"]["rows"] == 18
    assert proof["baseline_sha256"] == storage.digest_file(before)
    assert proof["candidate_sha256"] == storage.digest_file(after)
    assert "qc_results" in proof["algorithm"]["sample_fields"]
    assert "source_provenance" in proof["algorithm"]["record_fields"]
    assert set(proof["algorithm"]["decoder_sources"]) == {"storage", "compact", "columnar", "calibration", "qc"}


def test_logical_digest_ignores_string_aliases_but_preserves_float_bits():
    import math
    from icyseas_telemetry.storage_audit import _digest_rows
    text = "long-repeated-checksum-value"
    distinct = text.encode().decode()
    assert text == distinct and text is not distinct
    shared = {"left": text, "right": text, "number": 1.0}
    separate = {"left": text, "right": distinct, "number": 1.0}
    fields = ("left", "right", "number")
    assert _digest_rows(iter([shared]), fields) == _digest_rows(iter([separate]), fields)
    adjacent = {**shared, "number": math.nextafter(1.0, 2.0)}
    assert _digest_rows(iter([shared]), fields) != _digest_rows(iter([adjacent]), fields)
    assert _digest_rows(iter([{**shared, "number": 0.0}]), fields) != _digest_rows(iter([{**shared, "number": -0.0}]), fields)


def test_parallel_watcher_checks_only_finalized_segments_and_published_root(audited, tmp_path):
    pytest.importorskip("pyarrow")
    from icyseas_telemetry import Archive
    from icyseas_telemetry.storage_audit import watch_segment_equivalence
    source, baseline, _, _, _ = audited
    published = tmp_path / "watch-optimized"
    Archive.open(baseline).compact(published, segment_format="parquet", source_root=source,
                                  physical_line_ordinals=True, row_group_size=1)
    (published / "streams/ctd.01.samples/unfinalized.parquet.pending").write_bytes(b"unfinished")
    evidence = tmp_path / "proofs"
    result = watch_segment_equivalence(baseline, published.with_name(published.name + ".pending"),
                                       evidence, expected_segments=1, poll_seconds=0.1, workers=2)
    assert result["passed"] and result["verified_segments"] == 1
    proof = next(json.loads(path.read_text()) for path in evidence.glob("*.json") if path.name != "status.json")
    assert proof["passed"] and proof["baseline_samples"]["rows"] == 18
