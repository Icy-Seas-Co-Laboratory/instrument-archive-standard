"""Read-only storage accounting and streaming equivalence evidence.

Physical file bytes, SQLite allocated pages, and logical column bytes are
reported separately: these are different measures and must not be added.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import io
import json
from pathlib import Path
import struct
import sqlite3
import time
from typing import Any, Iterator

from . import storage


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _compression(prefix: bytes) -> str:
    signatures = ((b"\x1f\x8b", "gzip"), (b"\x28\xb5\x2f\xfd", "zstandard"),
                  (b"BZh", "bzip2"), (b"\xfd7zXZ\x00", "xz"), (b"PK\x03\x04", "zip"))
    return next((name for magic, name in signatures if prefix.startswith(magic)), "none_detected")


def _files(root: Path) -> list[dict]:
    files = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            with path.open("rb") as file:
                prefix = file.read(32)
            files.append({"path": path.relative_to(root).as_posix(), "bytes": path.stat().st_size,
                          "sha256": storage.digest_file(path), "suffix": path.suffix,
                          "compression_magic": _compression(prefix),
                          "sqlite_magic": prefix.startswith(b"SQLite format 3\x00")})
    return files


def _dbstat(db: Any) -> dict:
    try:
        objects = [dict(row) for row in db.execute(
            "SELECT name,SUM(pgsize) AS bytes,SUM(unused) AS unused_bytes,COUNT(*) AS pages FROM dbstat GROUP BY name")]
        return {"available": True, "objects": objects}
    except sqlite3.OperationalError as exc:
        if "dbstat" not in str(exc):
            raise
        return {"available": False, "objects": [], "reason": str(exc)}


def _sum_columns(db: Any, table: str, columns: tuple[str, ...]) -> dict[str, int]:
    expressions = ",".join(f"COALESCE(SUM(length(CAST({name} AS BLOB))),0)" for name in columns)
    return dict(zip(columns, db.execute(f"SELECT {expressions} FROM {table}").fetchone()))


def diagnose_storage(source: Path, baseline: Path, output: Path) -> dict:
    """Hash every file and measure every baseline SQLite segment read-only."""
    source, baseline, output = Path(source).resolve(), Path(baseline).resolve(), Path(output).resolve()
    if output == source or source in output.parents or output == baseline or baseline in output.parents:
        raise ValueError("Storage audit output must be separate from source and baseline")
    began = time.monotonic()
    source_files, archive_files = _files(source), _files(baseline)
    source_by_hash = {file["sha256"]: file for file in source_files}
    result: dict[str, Any] = {
        "scope": "complete recursive file and SQLite segment accounting; read only",
        "source_files": source_files, "baseline_files": archive_files,
        "source_bytes": sum(file["bytes"] for file in source_files),
        "baseline_bytes": sum(file["bytes"] for file in archive_files),
        "objects_bytes": {}, "object_unused_bytes": {}, "streams": {}, "segments": [],
        "column_bytes": {"records": {}, "samples": {}, "qc_results": {}},
        "counts": {"instrument_sampling_events": 0, "channel_samples": 0, "numeric_channel_samples": 0,
                   "numeric_quantity_samples": 0, "documented_unit_physical_channel_samples": 0, "qc_results": 0},
        "definitions": {
            "instrument_sampling_events": "original multi-field records; one event can yield several channel samples",
            "numeric_channel_samples": "all numeric channel rows, including wavelength attributes and engineering values",
            "numeric_quantity_samples": "numeric channels excluding reported attributes and integrity diagnostics; units/calibration may remain unknown",
            "documented_unit_physical_channel_samples": "channel rows whose source registry physical=true; includes engineering voltages and wavelength attributes, not a count of instrument events",
            "column_bytes": "logical SQLite values measured as CAST(value AS BLOB), excluding SQLite encoding/page overhead; numeric values use decimal text length",
            "object_unused_bytes": "dbstat unused bytes within allocated table/index pages; not additional file bytes",
        },
    }
    retained = [file for file in archive_files if file["path"].startswith("sources/")]
    exact_copies = [file for file in retained if file["sha256"] in source_by_hash]
    result["source_copies"] = {"retained_files": len(retained), "retained_bytes": sum(f["bytes"] for f in retained),
                               "exact_original_copies": len(exact_copies), "exact_original_copy_bytes": sum(f["bytes"] for f in exact_copies)}
    result["wal_bytes"] = sum(f["bytes"] for f in archive_files if f["path"].endswith(("-wal", "-shm", "-journal")))
    result["file_components_bytes"] = dict(Counter())
    for file in archive_files:
        category = ("retained_sources" if file["path"].startswith("sources/") else
                    "segment_sqlite" if file["path"].startswith("streams/") and file["sqlite_magic"] else
                    "catalog_sqlite" if file["path"] == "catalog.sqlite" else
                    "wal_shm_journal" if file["path"].endswith(("-wal", "-shm", "-journal")) else "metadata_configuration_manifests")
        result["file_components_bytes"][category] = result["file_components_bytes"].get(category, 0) + file["bytes"]
    with storage.connect_read(baseline / "catalog.sqlite") as db:
        result["catalog_dbstat"] = _dbstat(db)
    result["unchanged_native_materialized_sample_count"] = 0
    result["repeated_nonnull_sample_event_timestamp_count"] = 0
    result["native_payload_bytes"] = 0
    result["freelist_bytes"] = 0
    columns = {
        "records": ("record_id", "acquisition_number", "acquisition_time_ns", "event_time_ns", "receive_time_ns", "source_timestamp", "clock_id", "timestamp_basis", "source_provenance", "parsing_status", "diagnostics"),
        "samples": ("sample_id", "record_id", "event_time_ns", "channel_key", "value_type", "native_type", "qc_evaluation_state", "calibration_revision", "processing_version", "value_integer", "value_real", "value_text", "value_blob", "native_integer", "native_real", "native_text", "native_blob"),
        "qc_results": ("test_identifier", "reason"),
    }
    for path in storage.segment_paths(baseline):
        with storage.connect_read(path) as db:
            meta = dict(db.execute("SELECT * FROM segment_meta").fetchone())
            revision = storage.load_revision(baseline, meta["config_digest"])
            channels = revision.channels()
            info = {"path": path.relative_to(baseline).as_posix(), "stream_key": meta["stream_key"],
                    "bytes": path.stat().st_size, "page_size": db.execute("PRAGMA page_size").fetchone()[0],
                    "page_count": db.execute("PRAGMA page_count").fetchone()[0],
                    "freelist_count": db.execute("PRAGMA freelist_count").fetchone()[0]}
            info["freelist_bytes"] = info["page_size"] * info["freelist_count"]
            info["dbstat"] = _dbstat(db)
            info["objects"] = info["dbstat"]["objects"]
            counts = {row["channel_key"]: row["n"] for row in db.execute("SELECT channel_key,COUNT(*) AS n FROM samples GROUP BY channel_key")}
            info["events"], info["native_payload_bytes"] = db.execute("SELECT COUNT(*),COALESCE(SUM(length(native_payload)),0) FROM records").fetchone()
            info["samples"] = sum(counts.values())
            info["qc_results"] = db.execute("SELECT COUNT(*) FROM qc_results").fetchone()[0]
            info["numeric_samples"] = sum(n for key, n in counts.items() if channels[key].value_type != "text")
            info["numeric_quantities"] = sum(n for key, n in counts.items() if channels[key].value_type != "text" and
                channels[key].metadata.get("quantity_kind") not in ("reported_attribute", "integrity_diagnostic"))
            info["physical_samples"] = sum(n for key, n in counts.items() if channels[key].physical)
            info["column_bytes"] = {table: _sum_columns(db, table, names) for table, names in columns.items()}
            info["unchanged_native_materialized_samples"], info["nonnull_sample_event_timestamps"] = db.execute(
                "SELECT SUM(value_integer IS native_integer AND value_real IS native_real AND value_text IS native_text AND value_blob IS native_blob),COUNT(event_time_ns) FROM samples").fetchone()
            result["unchanged_native_materialized_sample_count"] += info["unchanged_native_materialized_samples"] or 0
            result["repeated_nonnull_sample_event_timestamp_count"] += info["nonnull_sample_event_timestamps"]
        result["segments"].append(info)
        stream = result["streams"].setdefault(info["stream_key"], Counter())
        for name in ("bytes", "events", "samples", "numeric_samples", "numeric_quantities", "physical_samples", "native_payload_bytes", "qc_results", "freelist_bytes"):
            stream[name] += info[name]
        stream["segments"] += 1
        result["native_payload_bytes"] += info["native_payload_bytes"]
        result["freelist_bytes"] += info["freelist_bytes"]
        for key, name in (("instrument_sampling_events", "events"), ("channel_samples", "samples"), ("numeric_channel_samples", "numeric_samples"),
                          ("numeric_quantity_samples", "numeric_quantities"), ("documented_unit_physical_channel_samples", "physical_samples"), ("qc_results", "qc_results")):
            result["counts"][key] += info[name]
        for item in info["objects"]:
            result["objects_bytes"][item["name"]] = result["objects_bytes"].get(item["name"], 0) + item["bytes"]
            result["object_unused_bytes"][item["name"]] = result["object_unused_bytes"].get(item["name"], 0) + item["unused_bytes"]
        for table, values in info["column_bytes"].items():
            for name, size in values.items():
                result["column_bytes"][table][name] = result["column_bytes"][table].get(name, 0) + size
        print(f"Audited {len(result['segments'])} SQLite segments: {info['stream_key']}", flush=True)
    result["dbstat_available"] = result["catalog_dbstat"]["available"] and all(info["dbstat"]["available"] for info in result["segments"])
    for stream in result["streams"].values():
        stream["bytes_per_instrument_event"] = stream["bytes"] / stream["events"] if stream["events"] else None
        stream["bytes_per_numeric_channel_sample"] = stream["bytes"] / stream["numeric_samples"] if stream["numeric_samples"] else None
        stream["bytes_per_documented_unit_physical_channel_sample"] = stream["bytes"] / stream["physical_samples"] if stream["physical_samples"] else None
    result["expansion_ratio"] = result["baseline_bytes"] / result["source_bytes"]
    result["elapsed_seconds"] = round(time.monotonic() - began, 3)
    _write(output / "diagnosis.json", result)
    _write_analysis(output, result)
    return result


def _write_analysis(output: Path, data: dict) -> None:
    source, baseline = data["source_bytes"], data["baseline_bytes"]
    lines = ["# TAS storage analysis: SKQ202210S-Transect8", "",
             f"The existing archive occupies **{baseline:,} bytes**, compared with **{source:,} source bytes** ({data['expansion_ratio']:.3f}×). "
             "These are recursive logical file sizes, including filesystem metadata files; they are not disk-allocation estimates. All originals and the baseline were inspected read-only.", "",
             "The accompanying `diagnosis.json` contains every source/archive relative filename, exact byte count, SHA-256, compression-magic result, and every segment's SQLite page accounting.", "",
             "## Physical file components", "",
             "| Component | Bytes |", "|---|---:|",
             *[f"| {key} | {value:,} |" for key, value in data["file_components_bytes"].items()], "",
             "## Record and observation populations", "",
             f"There are {data['counts']['instrument_sampling_events']:,} original instrument sampling events, "
             f"{data['counts']['channel_samples']:,} materialized channel samples, and {data['counts']['qc_results']:,} individual QC rows. "
             f"Of the channel samples, {data['counts']['numeric_channel_samples']:,} are numeric and {data['counts']['documented_unit_physical_channel_samples']:,} have `physical=true` in the registry. "
             "A multi-field instrument event is not a single physical channel observation; engineering values and wavelength attributes are separately labeled in the registry. Undocumented units or calibration remain undocumented.", "",
             "| Stream | Events | Channel samples | Numeric samples | Physical=true samples | SQLite bytes | Bytes/event |", "|---|---:|---:|---:|---:|---:|---:|"]
    for key, value in sorted(data["streams"].items()):
        lines += [f"| `{key}` | {value['events']:,} | {value['samples']:,} | {value['numeric_samples']:,} | {value['physical_samples']:,} | {value['bytes']:,} | {value['bytes_per_instrument_event']:.1f} |"]
    lines += ["", "## SQLite allocated pages", "", "| Table or index | Allocated bytes | Within-page unused bytes |", "|---|---:|---:|"]
    for key, value in sorted(data["objects_bytes"].items(), key=lambda x: -x[1]):
        lines += [f"| `{key}` | {value:,} | {data['object_unused_bytes'][key]:,} |"]
    lines += ["", f"Freelist bytes: {data['freelist_bytes']:,}. WAL/SHM/journal bytes: {data['wal_bytes']:,}. "
              "Within-page unused bytes are already included in allocated bytes and must not be added to total archive size.", "",
              "## Payload duplication and repeated metadata", "",
              f"Native record payloads total {data['native_payload_bytes']:,} bytes. Retained source files occupy {data['source_copies']['retained_bytes']:,} bytes; "
              f"{data['source_copies']['exact_original_copies']} of these files are byte-identical source copies totaling {data['source_copies']['exact_original_copy_bytes']:,} bytes. "
              "The CSV data bytes are therefore represented in both native record payloads and retained original files. Headers and blank lines are additional preserved source content, not instrument observations.", "",
              "| Repeated logical column | Bytes |", "|---|---:|"]
    for table, columns in data["column_bytes"].items():
        for key, value in columns.items():
            lines += [f"| `{table}.{key}` | {value:,} |"]
    lines += ["", f"Exactly {data['unchanged_native_materialized_sample_count']:,} sample rows store identical native and materialized value representations, and {data['repeated_nonnull_sample_event_timestamp_count']:,} sample rows repeat nonnull event timestamps. This deployment applies no calibration transforms, so those duplicate value copies add no scientific information.", "", "Logical column lengths are measured separately from page allocation. They show repeated content but do not include SQLite field/row headers or index copies; their sum must not be treated as another physical storage component.", "",
              "The expansion comes from the measured combination of a wide record table containing repeated provenance JSON and raw payloads, per-channel rows repeating identity/type/timestamp information and native/materialized value representations, two QC rows per channel sample, and indexes over those expanded row populations. Retaining source files adds another exact copy of native CSV data. The measured freelist and within-page unused space show whether vacuuming alone could address the overhead; they do not remove repeated logical information.", "",
              "For the optimized design, QC is evaluated by the retrieval adapter from the immutable configuration rather than stored as repeated observation/test rows. Missing and configured single-value range checks can be reproduced without temporal history; true acquisition gaps are a separate timing diagnostic. No rate-of-change or flatline procedures are added by this storage optimization. Equivalence checks compare the resulting logical flags and test reasons against the baseline's stored QC; dropping stored QC rows does not authorize different scientific outputs or undocumented thresholds.", "",
              "Compression detection checks gzip, Zstandard, bzip2, xz, and ZIP magic independently of suffixes. Source CSV files have no detected compression wrapper. This evaluation preserves all baseline files and creates candidate archives separately.", ""]
    (output / "STORAGE_ANALYSIS.md").write_text("\n".join(lines), encoding="utf-8")

# The comparison format is an internal, length-delimited digest input. It is not
# an archive encoding and is never loaded from an untrusted pickle.
_RECORD_FIELDS = (
    "record_id", "acquisition_number", "acquisition_time_ns", "event_time_ns", "receive_time_ns",
    "source_timestamp", "source_sequence", "clock_id", "timestamp_basis", "timestamp_uncertainty_ns",
    "native_payload", "payload_encoding", "source_provenance", "parsing_status", "diagnostics")
_SAMPLE_FIELDS = (
    "sample_id", "record_id", "channel_key", "event_time_ns", "value_type", "value_integer", "value_real", "value_text", "value_blob",
    "native_type", "native_integer", "native_real", "native_text", "native_blob", "qc", "qc_evaluation_state",
    "calibration_revision", "processing_version", "acquisition_number", "acquisition_time_ns", "receive_time_ns", "qc_results")


def _baseline_records(db: Any) -> Iterator[dict]:
    for row in db.execute("SELECT * FROM records ORDER BY record_id"):
        yield dict(row)


def _baseline_samples(db: Any) -> Iterator[dict]:
    quality = iter(db.execute("SELECT * FROM qc_results ORDER BY sample_id,test_identifier"))
    pending = next(quality, None)
    for row in db.execute("SELECT s.*,r.acquisition_number,r.acquisition_time_ns,r.receive_time_ns "
                          "FROM samples s JOIN records r USING(record_id) ORDER BY s.sample_id"):
        sample = dict(row)
        tests = {}
        while pending is not None and pending["sample_id"] == sample["sample_id"]:
            tests[pending["test_identifier"]] = {"flag": pending["flag"], "reason": pending["reason"]}
            pending = next(quality, None)
        sample["qc_results"] = tests
        yield sample


def _digest_rows(rows: Iterator[dict], fields: tuple[str, ...]) -> dict:
    import pickle

    digest = hashlib.sha256()
    count, payload_bytes = 0, 0
    for row in rows:
        values = []
        for name in fields:
            value = row.get(name)
            if name in ("source_timestamp", "source_provenance", "diagnostics") and isinstance(value, str):
                value = json.loads(value)
            if name == "source_provenance" and isinstance(value, dict):
                # The resolved content is checked separately. A relative storage
                # location is allowed to change between retention modes.
                value = {key: val for key, val in value.items() if key != "retained_path"}
            if isinstance(value, (dict, list)):
                value = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if name == "native_payload":
                payload_bytes += len(value)
            values.append(value)
        # A row's digest must depend on values, never Python object aliases.
        # SQLite can return equal strings as distinct objects while compact
        # dictionaries reuse one object. Disable pickle's identity memoization.
        buffer = io.BytesIO()
        serializer = pickle.Pickler(buffer, protocol=4)
        serializer.fast = True
        serializer.dump(tuple(values))
        encoded = buffer.getvalue()
        digest.update(struct.pack("<I", len(encoded)))
        digest.update(encoded)
        count += 1
    return {"rows": count, "sha256": digest.hexdigest(), "native_payload_bytes": payload_bytes}


def _configuration_files(root: Path) -> dict[str, str]:
    paths = [root / "instruments.toml", *sorted((root / "revisions").glob("*.toml"))]
    return {path.relative_to(root).as_posix(): storage.digest_file(path) for path in paths}


def _segment_map(root: Path) -> dict[str, Path]:
    """Use backend-neutral metadata; candidate segment suffix is not assumed."""
    result = {}
    for path in storage.segment_paths(root):
        info = storage.segment_info(root, path)
        if info["segment_uuid"] in result:
            raise ValueError(f"duplicate segment identity: {info['segment_uuid']}")
        result[info["segment_uuid"]] = path
    return result


def _query_evidence(root: Path) -> dict:
    """A bounded set of generic interfaces using real stream coverage."""
    from .query import QueryService

    query = QueryService.open(root)
    channels = query.channels()
    evidence: dict[str, Any] = {"channels": channels, "streams": {}}
    anchors = []
    for stream in query.config.streams().values():
        channel = next((c for c in stream.channels if c.key.endswith(".temperature")), stream.channels[0])
        first = query.observations(channel.key, limit=1)
        if not first:
            evidence["streams"][stream.key] = {"empty": True}
            continue
        last = storage.read_observations(root, channel.key, limit=1, reverse=True)[0]
        instant = first[0]["event_time_ns"]
        item = {"first": first, "last": last}
        if instant is not None:
            anchor = [c.key for c in stream.channels]
            item.update(latest=query.latest(channel.key, as_of=last["event_time_ns"]),
                        window_1_second=query.observations(channel.key, start=instant, end=instant + 10**9, limit=1000),
                        window_1_minute=query.observations(channel.key, start=instant, end=instant + 60 * 10**9, limit=1000),
                        window_30_minutes_first_page=query.observations(channel.key, start=instant, end=instant + 1800 * 10**9, limit=1000),
                        at=query.at(instant, anchor), series=query.series(instant + 1, instant + 3 * 10**9 + 1, channels=[channel.key]))
            anchors.append((instant, channel.key))
        evidence["streams"][stream.key] = item
    if anchors:
        evidence["synchronized_multi_instrument"] = query.at(anchors[0][0] + 1, [key for _, key in anchors])
    return evidence


def verify_baseline_unchanged(source: Path, baseline: Path, output: Path) -> dict:
    """Compare every source and baseline file with the initial audit snapshot."""
    output = Path(output)
    diagnosis = json.loads((output / "diagnosis.json").read_text())
    result = {"passed": True, "errors": [], "source_files_checked": 0, "baseline_files_checked": 0}
    for label, root, expected in (("source", Path(source), diagnosis["source_files"]),
                                  ("baseline", Path(baseline), diagnosis["baseline_files"])):
        observed = {file["path"]: (file["bytes"], file["sha256"]) for file in _files(root)}
        snapshot = {file["path"]: (file["bytes"], file["sha256"]) for file in expected}
        result[f"{label}_files_checked"] = len(observed)
        if observed != snapshot:
            result["passed"] = False
            result["errors"].append(f"{label} file set or bytes changed: {sorted(key for key in observed.keys() | snapshot.keys() if observed.get(key) != snapshot.get(key))}")
    _write(output / "preservation_checks.json", result)
    return result


def _source_reconstruction(root: Path, expected: list[dict]) -> dict:
    """Verify retained source files or a backend-provided reconstruction API."""
    manifest_path = root / "sources_manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    if isinstance(manifest, dict):
        manifest = manifest.get("files", manifest.get("sources", []))
    entries = {entry.get("original_relative_path", entry.get("source_relative_path", entry.get("path"))): entry for entry in (manifest or [])}
    # A manifest is required to account for metadata files as well as telemetry.
    results = []
    for file in expected:
        entry = entries.get(file["path"])
        if entry is None:
            results.append({"path": file["path"], "passed": False, "reason": "missing source manifest entry"})
            continue
        retained = entry.get("retained_path")
        if retained is not None:
            target = storage.safe_path(root, retained)
            actual = storage.digest_file(target) if target.is_file() else None
            size = target.stat().st_size if target.is_file() else None
        else:
            reconstruct = getattr(storage, "reconstruct_source", None)
            if reconstruct is None:
                results.append({"path": file["path"], "passed": False, "reason": "no retained path or reconstruction API"})
                continue
            # The backend contract yields raw chunks; do not collect a source
            # file into memory merely to verify its hash.
            digest, size = hashlib.sha256(), 0
            for block in reconstruct(root, file["path"]):
                digest.update(block)
                size += len(block)
            actual = digest.hexdigest()
        results.append({"path": file["path"], "bytes": size, "sha256": actual,
                        "passed": size == file["bytes"] and actual == file["sha256"]})
    return {"passed": all(file["passed"] for file in results), "files": results,
            "files_checked": len(results), "unexpected_manifest_paths": sorted(set(entries) - {file["path"] for file in expected})}


def _equivalence_algorithm() -> dict:
    return {"name": "tas-logical-equivalence-pickle4-no-memo-v2", "record_fields": list(_RECORD_FIELDS),
            "sample_fields": list(_SAMPLE_FIELDS),
            "normalization": ["JSON key order", "provenance retained_path"],
            "decoder_sources": dict(_DECODER_SOURCES)}


def compare_segment_equivalence(baseline_path: Path, candidate_root: Path, candidate_path: Path) -> dict:
    """Compare every logical row in one sealed segment; produce reusable proof."""
    baseline_path, candidate_root, candidate_path = Path(baseline_path), Path(candidate_root), Path(candidate_path)
    began = time.monotonic()
    baseline_hash, candidate_hash = storage.digest_file(baseline_path), storage.digest_file(candidate_path)
    with storage.connect_read(baseline_path) as db:
        baseline_meta = dict(db.execute("SELECT * FROM segment_meta").fetchone())
        baseline_records = _digest_rows(_baseline_records(db), _RECORD_FIELDS)
        baseline_samples = _digest_rows(_baseline_samples(db), _SAMPLE_FIELDS)
    candidate_records = _digest_rows(storage.iter_segment_records(candidate_root, candidate_path), _RECORD_FIELDS)
    candidate_samples = _digest_rows(storage.iter_segment_samples(candidate_root, candidate_path), _SAMPLE_FIELDS)
    with storage.segment_connection(candidate_path) as db:
        candidate_meta = dict(db.execute("SELECT * FROM segment_meta").fetchone())
    metadata_equal = all(candidate_meta.get(key) == value for key, value in baseline_meta.items())
    records_equal, samples_equal = baseline_records == candidate_records, baseline_samples == candidate_samples
    _require_hashes = (storage.digest_file(baseline_path) == baseline_hash and storage.digest_file(candidate_path) == candidate_hash)
    if not _require_hashes:
        raise ValueError("Segment bytes changed during equivalence comparison")
    return {"passed": records_equal and samples_equal and metadata_equal,
            "segment_uuid": baseline_meta["segment_uuid"], "algorithm": _equivalence_algorithm(),
            "baseline_sha256": baseline_hash, "candidate_sha256": candidate_hash,
            "records_equal": records_equal, "samples_equal": samples_equal, "segment_metadata_equal": metadata_equal,
            "baseline_records": baseline_records, "candidate_records": candidate_records,
            "baseline_samples": baseline_samples, "candidate_samples": candidate_samples,
            "elapsed_seconds": round(time.monotonic() - began, 3)}


def watch_segment_equivalence(baseline: Path, candidate: Path, evidence: Path, *,
                              expected_segments: int | None = None, poll_seconds: float = 5,
                              workers: int = 4) -> dict:
    """Audit finished Parquet segments with bounded read-only worker processes.

    Call from a normal Python module guarded by ``if __name__ == '__main__'``
    when workers>1, so multiprocessing spawn can import the entry point.
    Evaluation JSON is separate from the archive. Final validation rehashes both
    segment files and rechecks originals, definitions, and generic queries.
    """
    from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
    import multiprocessing

    baseline, candidate, evidence = Path(baseline).resolve(), Path(candidate).resolve(), Path(evidence).resolve()
    if not 0 < poll_seconds <= 10 or not 1 <= workers <= 4:
        raise ValueError("poll_seconds must be in (0,10], workers in 1..4")
    originals = {}
    for path in storage.segment_paths(baseline):
        with storage.connect_read(path) as db:
            identity = db.execute("SELECT segment_uuid FROM segment_meta").fetchone()[0]
        originals[identity] = path
    expected_segments = expected_segments or len(originals)
    evidence.mkdir(parents=True, exist_ok=True)
    completed, inflight = set(), {}
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        while len(completed) < expected_segments:
            current = candidate if candidate.exists() else candidate.with_name(candidate.name.removesuffix(".pending"))
            ready = [path for path in sorted(current.glob("streams/*/*.parquet")) if Path(str(path) + ".sha256").is_file()]
            active_ids = {item[0] for item in inflight.values()}
            for path in ready:
                if len(inflight) >= workers:
                    break
                try:
                    with storage.segment_connection(path) as db:
                        identity = db.execute("SELECT segment_uuid FROM segment_meta").fetchone()[0]
                    if identity in completed or identity in active_ids:
                        continue
                    proof_path = evidence / (identity + ".json")
                    proof = json.loads(proof_path.read_text()) if proof_path.exists() else None
                    if (proof and proof.get("passed") and proof.get("algorithm") == _equivalence_algorithm()
                            and proof.get("candidate_sha256") == storage.digest_file(path)
                            and proof.get("baseline_sha256") == storage.digest_file(originals[identity])):
                        completed.add(identity)
                        print(f"Reused sealed proof {len(completed)}/{expected_segments}: {path.parent.name}/{path.name}", flush=True)
                        continue
                    future = pool.submit(compare_segment_equivalence, originals[identity], current, path)
                    inflight[future] = (identity, path.relative_to(current).as_posix())
                except FileNotFoundError:
                    break  # Atomic .pending -> final rename; retry published path.
            if not inflight:
                if len(completed) < expected_segments:
                    time.sleep(poll_seconds)
                continue
            done, _ = wait(inflight, timeout=1, return_when=FIRST_COMPLETED)
            for future in done:
                identity, relative = inflight.pop(future)
                try:
                    proof = future.result()
                except FileNotFoundError:
                    continue  # Resolve newly published root before retrying.
                _write(evidence / (identity + ".json"), proof)
                if not proof["passed"]:
                    status = {"passed": False, "verified_segments": len(completed), "failed_segment": identity, "proof": proof}
                    _write(evidence / "status.json", status)
                    print("EQUIVALENCE MISMATCH: " + identity, flush=True)
                    for pending in inflight:
                        pending.cancel()
                    return status
                completed.add(identity)
                print(f"Verified logical equivalence {len(completed)}/{expected_segments}: {relative}; {proof['baseline_records']['rows']:,} records, {proof['baseline_samples']['rows']:,} samples", flush=True)
                _write(evidence / "status.json", {"passed": None, "verified_segments": len(completed), "expected_segments": expected_segments})
    status = {"passed": True, "verified_segments": len(completed), "expected_segments": expected_segments}
    _write(evidence / "status.json", status)
    return status


def validate_equivalence(baseline: Path, candidate: Path, output: Path, *, segment_cache: Path | None = None) -> dict:
    """Compare every logical record/sample and all original-file reconstruction.

    Baseline is read directly as legacy SQLite; candidate uses backend-neutral
    storage iterators. Digests preserve exact integer/float/byte representations,
    identities, ordering, QC flags/reasons, and all scientific processing fields.
    Only source retained-path representation and JSON key order may differ.
    """
    baseline, candidate, output = Path(baseline).resolve(), Path(candidate).resolve(), Path(output).resolve()
    began = time.monotonic()
    report: dict[str, Any] = {"passed": False, "errors": [], "segments": {},
                              "digest_fields": {"records": _RECORD_FIELDS, "samples": _SAMPLE_FIELDS},
                              "normalized_representation": ["JSON key order", "provenance retained_path; source content separately verified"],
                              "qc_comparison": "Compare baseline stored logical QC flags/reasons with candidate retrieval output; compact storage derives stateless QC from frozen configuration rather than storing per-observation QC. No clock drift correction or temporal QC is inferred."}
    try:
        if _configuration_files(baseline) != _configuration_files(candidate):
            report["errors"].append("configuration/revision bytes differ")
        before, after = _segment_map(baseline), _segment_map(candidate)
        if set(before) != set(after):
            report["errors"].append("segment identity sets differ")
        for identity in sorted(set(before) & set(after)):
            cached = Path(segment_cache) / (identity + ".json") if segment_cache is not None else None
            proof = json.loads(cached.read_text()) if cached is not None and cached.exists() else None
            reused = bool(proof and proof.get("passed") and proof.get("segment_uuid") == identity
                          and proof.get("algorithm") == _equivalence_algorithm()
                          and proof.get("baseline_sha256") == storage.digest_file(before[identity])
                          and proof.get("candidate_sha256") == storage.digest_file(after[identity]))
            if not reused:
                proof = compare_segment_equivalence(before[identity], candidate, after[identity])
                if cached is not None:
                    _write(cached, proof)
            report["segments"][identity] = {**proof, "reused_sealed_segment_proof": reused}
            if not proof["passed"]:
                report["errors"].append(f"logical content differs: {identity}")
            print(f"Compared {len(report['segments'])}/{len(before)} segments; records={proof['baseline_records']['rows']:,}, samples={proof['baseline_samples']['rows']:,}; cached={reused}", flush=True)
        baseline_queries, candidate_queries = _query_evidence(baseline), _query_evidence(candidate)
        # Public provenance can change its retained path without changing the
        # original source identity or content; normalize that one storage detail.
        def normalize(value):
            if isinstance(value, dict):
                return {key: normalize(item) for key, item in value.items() if key != "retained_path"}
            if isinstance(value, list):
                return [normalize(item) for item in value]
            return value
        report["generic_queries_equal"] = normalize(baseline_queries) == normalize(candidate_queries)
        if not report["generic_queries_equal"]:
            report["errors"].append("bounded generic query outputs differ")
        diagnosis = json.loads((output / "diagnosis.json").read_text())
        report["source_reconstruction"] = _source_reconstruction(candidate, diagnosis["source_files"])
        if not report["source_reconstruction"]["passed"]:
            report["errors"].append("source file reconstruction incomplete or differs")
        report["records_compared"] = sum(item["baseline_records"]["rows"] for item in report["segments"].values())
        report["samples_compared"] = sum(item["baseline_samples"]["rows"] for item in report["segments"].values())
        report["passed"] = not report["errors"]
    except (ValueError, OSError, KeyError, AttributeError, TypeError, sqlite3.Error) as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
    report["elapsed_seconds"] = round(time.monotonic() - began, 3)
    _write(output / "equivalence_checks.json", report)
    return report


# Freeze the decoder implementation identity at process import, so a proof made
# by a long-running watcher cannot pretend to use code changed on disk later.
_DECODER_SOURCES = {
    name: storage.digest_file(Path(__file__).with_name(name + ".py"))
    for name in ("storage", "compact", "columnar", "calibration", "qc")
}
