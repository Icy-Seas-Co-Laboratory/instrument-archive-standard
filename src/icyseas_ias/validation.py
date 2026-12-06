"""Inspect portable archives without modifying scientific data or their catalog."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import struct
from uuid import UUID

from .config import configuration_digest, load_config
from .identities import check_identity_history
from .timeutil import ensure_ns
from . import storage


def validate_archive(root: str | Path) -> dict:
    root = Path(root).resolve()
    from .compact_validation import needs_compact_validation, validate_archive as validate_compact_archive
    try:
        if needs_compact_validation(root):
            return validate_compact_archive(root)
    except (ValueError, OSError, sqlite3.DatabaseError) as exc:
        return {"valid": False, "errors": [str(exc)], "warnings": [], "segments": 0}
    errors: list[str] = []
    warnings: list[str] = []
    revisions = {}
    try:
        current_path = storage.safe_path(root, "instruments.toml")
        current = load_config(current_path)
        digest = configuration_digest(current_path.read_bytes())
        if not storage.safe_path(root, f"revisions/{digest}.toml").exists():
            errors.append("Active configuration has no matching revision snapshot; open a writer to activate it")
        for path in storage.safe_path(root, "revisions").glob("*.toml"):
            path = storage.safe_path(root, path.relative_to(root))
            if configuration_digest(path.read_bytes()) != path.stem:
                errors.append(f"Configuration revision digest mismatch: {path.name}")
            previous = load_config(path)
            check_identity_history(current, previous)
            revisions[path.stem] = previous
    except (ValueError, OSError) as exc:
        return {"valid": False, "errors": [f"Configuration: {exc}"], "warnings": warnings, "segments": 0}
    seen_segments = set()
    # Acquisition numbers increase across segments. Keep one interval per
    # segment rather than retaining millions of individual record numbers.
    acquisition_intervals: dict[str, list[tuple[int, int, str]]] = {}
    revision_streams = {digest: config.streams() for digest, config in revisions.items()}
    revision_channels = {digest: config.channels() for digest, config in revisions.items()}
    segment_count = 0
    catalog_infos = {}
    checked_sources: dict[str, str | None] = {}

    def check_source(source: dict, relative: str) -> None:
        if not isinstance(source, dict):
            raise ValueError("source provenance must be a JSON object")
        retained = source.get("retained_path")
        if retained:
            if retained not in checked_sources:
                original = storage.safe_path(root, retained)
                checked_sources[retained] = storage.digest_file(original) if original.is_file() else None
            if checked_sources[retained] != source.get("sha256"):
                errors.append(f"{relative}: retained source missing or checksum mismatch: {retained}")
    try:
        catalog = storage.safe_path(root, "catalog.sqlite")
        if catalog.exists():
            with storage.connect_read(catalog) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    errors.append("Catalog integrity check failed; rebuild-index")
                catalog_infos = {r["path"]: dict(r) for r in db.execute("SELECT * FROM segments")}
        else:
            warnings.append("Catalog is missing; queries scan segments. Run rebuild-index.")
        for path in storage.segment_paths(root):
            segment_count += 1
            relative = path.relative_to(root).as_posix()
            try:
                with storage.connect_read(path) as db:
                    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
                    if integrity != "ok":
                        errors.append(f"{relative}: SQLite integrity: {integrity}")
                        continue
                    for violation in db.execute("PRAGMA foreign_key_check"):
                        errors.append(f"{relative}: foreign key violation {tuple(violation)}")
                    meta_rows = db.execute("SELECT * FROM segment_meta").fetchall()
                    if len(meta_rows) != 1:
                        errors.append(f"{relative}: expected one segment_meta row")
                        continue
                    meta = dict(meta_rows[0])
                    UUID(meta["segment_uuid"])
                    if meta["segment_uuid"] in seen_segments:
                        errors.append(f"{relative}: duplicate segment UUID")
                    seen_segments.add(meta["segment_uuid"])
                    config = revisions.get(meta["config_digest"])
                    if config is None:
                        errors.append(f"{relative}: configuration snapshot is missing")
                        continue
                    stream = revision_streams[meta["config_digest"]].get(meta["stream_key"])
                    if stream is None:
                        errors.append(f"{relative}: stream absent from revision")
                        continue
                    instrument = config.instrument_for_stream(stream.key)
                    expected = {"stream_uuid": stream.uuid, "device_uuid": instrument.device_uuid,
                                "installation_uuid": instrument.installation_uuid, "instrument_key": instrument.key}
                    for field, value in expected.items():
                        if meta[field] != str(value):
                            errors.append(f"{relative}: {field} differs from configuration snapshot")
                    channels = revision_channels[meta["config_digest"]]
                    stream_channels = {channel.key for channel in stream.channels}
                    minimum, maximum, count, unique_count = db.execute("""
                        SELECT MIN(acquisition_number),MAX(acquisition_number),
                               COUNT(*),COUNT(DISTINCT acquisition_number) FROM records
                    """).fetchone()
                    if count != unique_count:
                        errors.append(f"{relative}: duplicate acquisition record numbers")
                    if count:
                        acquisition_intervals.setdefault(stream.key, []).append((minimum, maximum, relative))
                    # A single join catches invalid records with samples; doing
                    # this once avoids a separate lookup for each source row.
                    if db.execute("""SELECT 1 FROM records r WHERE r.parsing_status!='ok'
                        AND EXISTS (SELECT 1 FROM samples s WHERE s.record_id=r.record_id)
                        LIMIT 1""").fetchone():
                        errors.append(f"{relative}: invalid source record has materialized samples")
                    # Native payloads are verified by sealed/source checksums.
                    # Do not transfer those large blobs merely to inspect time
                    # fields and JSON provenance.
                    for row in db.execute("""SELECT acquisition_time_ns,event_time_ns,
                        receive_time_ns,source_sequence,timestamp_uncertainty_ns,clock_id,
                        source_provenance,diagnostics,source_timestamp FROM records"""):
                        for field in ("acquisition_time_ns", "event_time_ns", "receive_time_ns", "source_sequence", "timestamp_uncertainty_ns"):
                            if row[field] is not None:
                                ensure_ns(row[field])
                        if row["clock_id"] != stream.clock_id:
                            errors.append(f"{relative}: record clock differs from stream configuration")
                        if row["timestamp_uncertainty_ns"] is not None and row["timestamp_uncertainty_ns"] < 0:
                            errors.append(f"{relative}: negative timestamp uncertainty")
                        provenance = json.loads(row["source_provenance"])
                        check_source(provenance, relative)
                        if provenance.get("timestamp_sidecar"):
                            check_source(provenance["timestamp_sidecar"], relative)
                        for key in ("diagnostics", "source_timestamp"):
                            json.loads(row[key])
                    # Metadata checks need distinct references, not every
                    # scalar measurement transferred into Python.
                    for row in db.execute("""SELECT DISTINCT channel_key,calibration_revision
                                              FROM samples"""):
                        channel = channels.get(row["channel_key"])
                        if channel is None or channel.key not in stream_channels:
                            errors.append(f"{relative}: sample channel absent from stream configuration")
                            continue
                        if row["calibration_revision"] and (not channel.calibration or row["calibration_revision"] != channel.calibration.revision):
                            errors.append(f"{relative}: sample calibration revision mismatch")
                    if db.execute("""SELECT 1 FROM samples s JOIN records r USING(record_id)
                        WHERE s.event_time_ns IS NOT r.event_time_ns LIMIT 1""").fetchone():
                        errors.append(f"{relative}: sample timestamp differs from source record")
                    # Allowed QARTOD flags have the same numeric order as the
                    # primary severity rule: 9,4,3,2,1. SQLite checks every test
                    # and sample, returning just the two failure indicators.
                    qc_checks = db.execute("""SELECT
                            MAX(q.primary_qc IS NULL) missing,
                            MAX(q.primary_qc != s.qc) mismatch
                        FROM samples s LEFT JOIN (
                            SELECT sample_id,MAX(flag) primary_qc
                            FROM qc_results GROUP BY sample_id
                        ) q ON q.sample_id=s.sample_id""").fetchone()
                    if qc_checks["missing"]:
                        errors.append(f"{relative}: missing individual QC results")
                    if qc_checks["mismatch"]:
                        errors.append(f"{relative}: primary QC differs from individual test aggregation")
                    # Scalar decoding only returns an existing SQLite column.
                    # Arrays and uint64 actually unpack blobs, so retain their
                    # complete decoding checks for both native/derived values.
                    for row in db.execute("""SELECT * FROM samples
                        WHERE value_type GLOB '*_array' OR native_type GLOB '*_array'
                           OR value_type='uint64' OR native_type='uint64'"""):
                        storage.decode_value(row)
                        storage.decode_value(row, "native")
                    indexes = {r[1] for table in ("records", "samples") for r in db.execute(f"PRAGMA index_list({table})")}
                    if not {"records_event_time", "records_receive_time", "samples_channel_time"} <= indexes:
                        errors.append(f"{relative}: required time indexes missing")
                if meta["sealed"]:
                    sidecar = storage.safe_path(root, relative + ".sha256")
                    actual = storage.digest_file(path)
                    if not sidecar.exists() or sidecar.read_text().strip() != actual:
                        errors.append(f"{relative}: sealed checksum missing or mismatched")
                    if Path(str(path) + "-wal").exists() and Path(str(path) + "-wal").stat().st_size:
                        errors.append(f"{relative}: sealed segment depends on a WAL")
                    if relative in catalog_infos and catalog_infos[relative]["checksum"] != actual:
                        errors.append(f"{relative}: catalog checksum mismatch")
                else:
                    warnings.append(f"Active segment: {relative}; seal before copying")
                actual_info = storage.segment_info(root, path)
                if relative not in catalog_infos:
                    warnings.append(f"Catalog entry missing: {relative}; rebuild-index")
                elif any(catalog_infos[relative][k] != v for k, v in actual_info.items()):
                    warnings.append(f"Catalog entry stale: {relative}; rebuild-index")
            except (ValueError, KeyError, TypeError, OSError, struct.error, sqlite3.DatabaseError) as exc:
                errors.append(f"{relative}: {exc}")
        actual_paths = {p.relative_to(root).as_posix() for p in storage.segment_paths(root)}
        for intervals in acquisition_intervals.values():
            previous_maximum = None
            for minimum, maximum, relative in sorted(intervals):
                if previous_maximum is not None and minimum <= previous_maximum:
                    errors.append(f"{relative}: duplicate or overlapping acquisition record numbers across segments")
                previous_maximum = max(previous_maximum, maximum) if previous_maximum is not None else maximum
        for relative in catalog_infos:
            storage.safe_path(root, relative)
            if relative not in actual_paths:
                errors.append(f"Catalog references missing segment: {relative}")
    except (ValueError, OSError, sqlite3.DatabaseError) as exc:
        errors.append(str(exc))
    return {"valid": not errors, "errors": errors, "warnings": warnings, "segments": segment_count}
