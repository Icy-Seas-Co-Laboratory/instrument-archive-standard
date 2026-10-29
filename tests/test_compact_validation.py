"""Corruption cases for mixed-layout structural and semantic validation."""
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.dpi_convert import convert
from icyseas_telemetry.dpi_registry import PUBLISHERS
from icyseas_telemetry.optimization import optimize_archive


@pytest.fixture
def baseline(tmp_path):
    source = tmp_path / "source"
    publisher = source / "CTD 1 Publisher"
    publisher.mkdir(parents=True)
    payload = (b"3741293410.40489101,12.4745000000000008,0.24257999999999999,-0.214,"
               b"-0.212527038,1.67700000000000005,1458.85699999999997\r\n")
    (publisher / "first.csv").write_bytes(PUBLISHERS[publisher.name].header.encode() + b"\r\n" + payload + payload)
    (source / ".DS_Store").write_bytes(b"opaque metadata")
    output = tmp_path / "baseline"
    convert(source, output, time_reference="labview-utc")
    return source, output / "archive"


def _optimized(baseline, tmp_path, kind="sqlite"):
    source, original = baseline
    destination = tmp_path / ("optimized-" + kind)
    optimize_archive(original, destination, source_root=source, segment_format=kind,
                     physical_line_ordinals=True, row_group_size=1)
    return destination


def _change(root, sql, parameters=()):
    path = storage.segment_paths(root)[0]
    with sqlite3.connect(path) as db:
        db.execute(sql, parameters)
    # Keep checksums valid to ensure a semantic defect is independently found.
    Path(str(path) + ".sha256").write_text(storage.digest_file(path) + "\n")
    storage.update_catalog(root, path)


@pytest.mark.parametrize("kind", ["sqlite", "parquet"])
def test_public_validation_of_compact_and_parquet(baseline, tmp_path, kind):
    if kind == "parquet":
        pytest.importorskip("pyarrow")
    root = _optimized(baseline, tmp_path, kind)
    result = Archive.open(root).validate()
    assert result["valid"], result["errors"]
    assert result["segments"] == 1 and result["source_files_verified"] == 2
    assert "derived at retrieval" in result["qc_policy"]
    (root / "catalog.sqlite").unlink()
    assert Archive.open(root).validate()["valid"]
    assert any("Catalog" in warning for warning in Archive.open(root).validate()["warnings"])


def test_stored_definitions_and_clock_must_match_immutable_toml(baseline, tmp_path):
    root = _optimized(baseline, tmp_path)
    path = storage.segment_paths(root)[0]
    with storage.connect_read(path) as db:
        definitions = json.loads(db.execute("SELECT value FROM compact_meta WHERE key='channel_definitions'").fetchone()[0])
    definitions["ctd.01.temperature"]["units"] = "invented_units"
    _change(root, "UPDATE compact_meta SET value=? WHERE key='channel_definitions'", (json.dumps(definitions),))
    assert any("definitions differ" in error for error in Archive.open(root).validate()["errors"])


@pytest.mark.parametrize("mutation,needle", [
    ("UPDATE records SET c0_native=1e999", "invalid compact values"),
    ("UPDATE records SET source_byte_offset=9999999 WHERE record_id=1", "byte range"),
    ("UPDATE records SET c0_sample_id=1 WHERE record_id=2", "duplicate sample IDs"),
    ("UPDATE compact_dictionary SET payload=replace(payload,'labview_acquisition_clock_unverified','wrong_clock') WHERE kind='record'", "record clock"),
    ("UPDATE compact_dictionary SET payload=replace(payload,'\"parsing_status\":\"ok\"','\"parsing_status\":\"invalid\"') WHERE kind='record'", "invalid source record"),
])
def test_semantic_defects_fail_even_with_updated_file_checksums(baseline, tmp_path, mutation, needle):
    root = _optimized(baseline, tmp_path)
    _change(root, mutation)
    result = Archive.open(root).validate()
    assert not result["valid"]
    assert any(needle in error for error in result["errors"]), result["errors"]


def test_source_manifest_checksum_and_pending_artifact_handling(baseline, tmp_path):
    root = _optimized(baseline, tmp_path)
    pending = root / "streams" / "ctd.01.samples" / "new.parquet.pending"
    pending.write_bytes(b"not finalized")
    result = Archive.open(root).validate()
    assert result["valid"] and result["segments"] == 1
    assert any("Unfinalized" in warning for warning in result["warnings"])
    manifest = json.loads((root / "sources_manifest.json").read_text())
    (root / manifest["files"][0]["retained_path"]).write_bytes(b"changed original")
    result = Archive.open(root).validate()
    assert not result["valid"] and any("source checksum" in error for error in result["errors"])


def test_revision_digest_and_segment_uuid_duplicates_fail(baseline, tmp_path):
    root = _optimized(baseline, tmp_path)
    original = storage.segment_paths(root)[0]
    duplicate = original.with_name("duplicate.sqlite")
    shutil.copyfile(original, duplicate)
    shutil.copyfile(Path(str(original) + ".sha256"), Path(str(duplicate) + ".sha256"))
    assert any("duplicate segment UUID" in error for error in Archive.open(root).validate()["errors"])
    duplicate.unlink(); Path(str(duplicate) + ".sha256").unlink()
    revision = next((root / "revisions").glob("*.toml"))
    revision.write_bytes(revision.read_bytes() + b"\n# modified\n")
    assert any("revision checksum" in error for error in Archive.open(root).validate()["errors"])


def test_mixed_archive_validates_legacy_and_compact_segments(baseline, tmp_path):
    source, _ = baseline
    second = source / "CTD 2 Publisher"
    second.mkdir()
    first_file = next((source / "CTD 1 Publisher").glob("*.csv"))
    (second / "second.csv").write_bytes(first_file.read_bytes())
    assessment = tmp_path / "both-baseline"
    convert(source, assessment, time_reference="labview-utc")
    root = tmp_path / "mixed"
    optimize_archive(assessment / "archive", root, source_root=source, segment_format="sqlite", physical_line_ordinals=True)
    legacy = next((assessment / "archive" / "streams" / "ctd.02.samples").glob("*.sqlite"))
    target = root / legacy.relative_to(assessment / "archive")
    shutil.copyfile(legacy, target)
    shutil.copyfile(Path(str(legacy) + ".sha256"), Path(str(target) + ".sha256"))
    storage.rebuild_index(root)
    result = Archive.open(root).validate()
    assert result["valid"], result["errors"]
    assert result["segments"] == 2


def test_parquet_declared_statistics_must_match_all_physical_rows(baseline, tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    root = _optimized(baseline, tmp_path, "parquet")
    path = storage.segment_paths(root)[0]
    table = pq.read_table(path)
    metadata = dict(table.schema.metadata)
    declared = json.loads(metadata[b"tas.metadata"])
    declared["statistics"]["record_count"] += 1
    metadata[b"tas.metadata"] = json.dumps(declared).encode()
    pq.write_table(table.replace_schema_metadata(metadata), path, compression="zstd")
    Path(str(path) + ".sha256").write_text(storage.digest_file(path) + "\n")
    storage.update_catalog(root, path)
    result = Archive.open(root).validate()
    assert not result["valid"] and any("footer statistics" in error for error in result["errors"])


@pytest.mark.parametrize("value,kind", [
    (b"bad", "uint64"), (b"bad", "float64_array"),
    (__import__("struct").pack("<d", float("inf")), "float64_array"),
    (float("nan"), "float64"), (256, "uint8"), (-129, "int8"),
])
def test_invalid_numeric_and_binary_representations(value, kind):
    from icyseas_telemetry.compact_validation import _value
    with pytest.raises(ValueError):
        _value(value, kind)


@pytest.mark.parametrize("kind", ["sqlite", "parquet"])
def test_lazy_calibration_mode_two_is_validated_from_frozen_revision(tmp_path, kind):
    if kind == "parquet":
        pytest.importorskip("pyarrow")
    example = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
    archive = Archive.create(tmp_path / "lazy-live", example, storage_layout="compact")
    with archive.writer() as writer:
        writer.append("ctd.01.csv", b"2026-01-02T00:00:00Z,2000,34,10\n")
        writer.seal()
    path = storage.segment_paths(archive.root)[0]
    with storage.connect_read(path) as db:
        assert db.execute("SELECT c0_changed FROM records").fetchone()[0] == 2
    assert archive.validate()["valid"]
    if kind == "parquet":
        archive.compact(tmp_path / "lazy-sealed", segment_format="parquet", retention="inline")
        archive = Archive.open(tmp_path / "lazy-sealed")
    result = archive.validate()
    assert result["valid"], result["errors"]
    assert archive.observations("ctd.01.temperature")[0]["value"] == 15
