"""Bounded structural and semantic validation for mixed TAS archive layouts.

Compact QC is derived from immutable channel definitions at retrieval. Validation
checks those definitions and the stored typed inputs, without inventing a second
QC store or requiring temporal history. SQLite scalar checks run in SQL; Parquet
is checked one physical row at a time.
"""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import sqlite3
import struct
from uuid import UUID

from . import compact, storage
from .config import configuration_digest, load_config
from .identities import check_identity_history
from .timeutil import ensure_ns


def needs_compact_validation(root: Path) -> bool:
    for path in storage.segment_paths(root):
        if path.suffix == ".parquet":
            return True
        with storage.connect_read(path) as db:
            if compact.is_compact(db):
                return True
    return False


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _value(value, kind):
    if value is None:
        return
    if kind == "text":
        _require(isinstance(value, str), "non-text value in text channel")
    elif kind == "uint64":
        _require(isinstance(value, bytes) and len(value) == 8, "invalid uint64 binary width")
        struct.unpack("<Q", value)
    elif kind.endswith("_array"):
        base = kind.removesuffix("_array")
        fmt = storage.ARRAY_FORMATS[base]
        width = struct.calcsize(fmt)
        _require(isinstance(value, bytes) and len(value) % width == 0, "invalid array binary width")
        if base.startswith("float"):
            _require(all(math.isfinite(item[0]) for item in struct.iter_unpack("<" + fmt, value)), "nonfinite array value")
    elif kind.startswith(("int", "uint")):
        _require(isinstance(value, int) and not isinstance(value, bool), "non-integer channel value")
        unsigned = kind.startswith("uint")
        bits = int(kind[4:] if unsigned else kind[3:])
        low, high = (0, 2**bits - 1) if unsigned else (-(2**(bits-1)), 2**(bits-1)-1)
        _require(low <= value <= high, f"value outside {kind} range")
    else:
        _require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value), "nonfinite or nonnumeric channel value")
        if kind == "float32":
            _require(abs(value) <= 3.4028234663852886e38, "value outside float32 range")


class _Sources:
    def __init__(self, root):
        self.root = root
        self.verified = {}
        self.manifest = {}
        path = root / "sources_manifest.json"
        if path.exists():
            data = json.loads(path.read_text())
            for entry in data["files"]:
                relative = entry["original_relative_path"]
                storage.safe_path(root, relative)
                _require(relative not in self.manifest, "duplicate original source path in source manifest")
                self.manifest[relative] = entry
                actual = self.check(entry)
                _require(actual["bytes"] == entry["bytes"], f"source manifest size mismatch: {relative}")
            listed = {entry["retained_path"] for entry in self.manifest.values()}
            actual = {p.relative_to(root).as_posix() for p in (root / "sources").rglob("*") if p.is_file()}
            # Inline archives may have no manifest originals; reference archives
            # must account for every retained file, including filesystem metadata.
            _require(actual == listed, "retained source files differ from source manifest")
        elif (root / "format.json").exists():
            _require(json.loads((root / "format.json").read_text()).get("retention") != "source-reference", "source-reference archive is missing source manifest")

    def check(self, provenance):
        _require(isinstance(provenance, dict), "source provenance must be an object")
        retained = provenance.get("retained_path")
        if retained is None:
            return None
        if retained not in self.verified:
            path = storage.safe_path(self.root, retained)
            _require(path.is_file(), f"retained source missing: {retained}")
            self.verified[retained] = {"bytes": path.stat().st_size, "sha256": storage.digest_file(path)}
        actual = self.verified[retained]
        _require(actual["sha256"] == provenance.get("sha256"), f"retained source checksum mismatch: {retained}")
        if self.manifest:
            relative = provenance.get("source_relative_path")
            if relative is not None:
                _require(relative in self.manifest and self.manifest[relative]["retained_path"] == retained,
                         "record source identity differs from source manifest")
        sidecar = provenance.get("timestamp_sidecar")
        if sidecar:
            self.check(sidecar)
        return actual


def _record_profile(profile, stream):
    _require(profile["clock_id"] == stream.clock_id, "record clock differs from frozen configuration")
    _require(profile["timestamp_basis"] in ("device", "GPS", "gps", "acquisition", "reception", "reconstructed", "unknown"), "invalid timestamp basis")
    uncertainty = profile.get("timestamp_uncertainty_ns")
    if uncertainty is not None:
        ensure_ns(uncertainty)
        _require(uncertainty >= 0, "negative timestamp uncertainty")
    _require(profile["parsing_status"] in ("ok", "invalid"), "invalid parsing status")
    diagnostics = profile["diagnostics"]
    _require(isinstance(json.loads(diagnostics) if isinstance(diagnostics, str) else diagnostics, list), "diagnostics must be a list")


def _sample_profile(profile, channel, definition):
    _require(profile["native_type"] == definition["native_type"] and profile["value_type"] == definition["value_type"], "sample types differ from frozen configuration")
    _require(isinstance(profile.get("processing_version"), str) and profile["processing_version"], "sample processing version missing")
    expected = channel.calibration.revision if channel.calibration else None
    _require(profile.get("calibration_revision") in (None, expected), "sample calibration revision differs from frozen configuration")
    _require(not any(key in profile for key in ("qc", "qc_results", "qc_evaluation_state")), "compact sample profile contains stored QC")


def _metadata(db, stream, sources):
    meta = {row["key"]: row["value"] for row in db.execute("SELECT * FROM compact_meta")}
    _require(meta["format_version"] == "0.2.0", "unsupported compact format version")
    _require(meta["stream_key"] == stream.key, "compact stream key differs from frozen configuration")
    expected = {channel.key: channel.model_dump(mode="json") for channel in stream.channels}
    _require(json.loads(meta["channel_definitions"]) == expected, "stored compact channel definitions differ from immutable TOML")
    _record_profile(json.loads(meta["record_defaults"]), stream)
    layout = compact._layout(db)
    native_types = dict(stream.parser.types)
    native_types.update({field.name: field.type + ("_array" if field.count > 1 else "") for field in stream.parser.fields})
    _require([item["channel_key"] for item in layout.channels] == [c.key for c in stream.channels], "compact channel order/identity differs from frozen configuration")
    _require([item["channel_id"] for item in layout.channels] == list(range(len(stream.channels))), "compact channel IDs must be contiguous")
    for definition, channel in zip(layout.channels, stream.channels):
        _require(definition["native_type"] == native_types.get(channel.input_field, channel.value_type), "compact native type differs from parser configuration")
        _require(definition["value_type"] == channel.value_type, "compact output type differs from channel configuration")
    layout.audit_kinds = {row["dictionary_id"]: row["kind"] for row in db.execute("SELECT dictionary_id,kind FROM compact_dictionary")}
    for row in db.execute("SELECT kind,payload FROM compact_dictionary"):
        value = json.loads(row["payload"])
        _require(isinstance(value, dict), "compact metadata profile must be an object")
        if row["kind"] == "record":
            _record_profile(value, stream)
        elif row["kind"] == "source":
            sources.check(value)
        elif row["kind"] == "sample":
            _require(not any(key in value for key in ("qc", "qc_results", "qc_evaluation_state")), "compact dictionary contains stored QC")
        else:
            raise ValueError("unknown compact dictionary kind")
    return layout


def _sql_value_error(column, kind):
    if kind == "text":
        condition = f"typeof({column})!='text'"
    elif kind == "uint64" or kind.endswith("_array"):
        width = 8 if kind == "uint64" else struct.calcsize(storage.ARRAY_FORMATS[kind.removesuffix("_array")])
        condition = f"typeof({column})!='blob' OR length({column})%{width}!=0"
        if kind == "uint64":
            condition += f" OR length({column})!=8"
    elif kind.startswith(("int", "uint")):
        unsigned = kind.startswith("uint")
        bits = int(kind[4:] if unsigned else kind[3:])
        low, high = (0, 2**bits-1) if unsigned else (-(2**(bits-1)), 2**(bits-1)-1)
        condition = f"typeof({column})!='integer' OR {column}<{low} OR {column}>{high}"
    else:
        maximum = 3.4028234663852886e38 if kind == "float32" else 1.7976931348623157e308
        condition = f"typeof({column}) NOT IN ('real','integer') OR abs({column})>{maximum}"
    return f"({column} IS NOT NULL AND ({condition}))"


def _profile(layout, dictionary_id, details, kind):
    if dictionary_id is not None:
        _require(layout.audit_kinds.get(dictionary_id) == kind, f"wrong compact dictionary kind for {kind} profile")
    result = layout.lookup(dictionary_id, details)
    _require(isinstance(result, dict), "compact profile is not an object")
    return result


def _lazy(db, row, channel):
    _require(channel.calibration is not None, "lazy mode requires a frozen calibration")
    for sample in compact.decode_samples(db, row, [channel.key]):
        kind = sample["value_type"]
        column = "value_" + ("blob" if kind == "uint64" or kind.endswith("_array") else "text" if kind == "text" else "integer" if kind.startswith(("int", "uint")) else "real")
        _value(sample[column], kind)


def _sqlite_compact(db, stream, layout, sources):
    _require(not db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('samples','qc_results')").fetchone(), "compact layout contains per-observation sample/QC tables")
    time_columns = ("acquisition_number", "acquisition_time_ns", "event_time_ns", "receive_time_ns", "source_sequence")
    invalid_time = " OR ".join(f"({name} IS NOT NULL AND typeof({name})!='integer')" for name in time_columns)
    _require(not db.execute(f"SELECT 1 FROM records WHERE {invalid_time} LIMIT 1").fetchone(), "invalid integer time or sequence value")
    _require(not db.execute("SELECT 1 FROM records WHERE NOT json_valid(source_timestamp) LIMIT 1").fetchone(), "invalid source timestamp JSON")
    for row in db.execute("SELECT DISTINCT record_profile,record_details FROM records"):
        _record_profile(_profile(layout, *row, "record"), stream)
    for row in db.execute("SELECT DISTINCT source_profile,source_details FROM records"):
        sources.check(_profile(layout, *row, "source"))
    for row in db.execute("SELECT source_profile,source_details,MIN(source_byte_offset) lo,MAX(source_byte_offset+source_byte_length) hi FROM records "
                          "WHERE native_payload IS NULL GROUP BY source_profile,source_details"):
        actual = sources.check(_profile(layout, row["source_profile"], row["source_details"], "source"))
        _require(actual is not None and row["lo"] is not None and row["lo"] >= 0 and row["hi"] <= actual["bytes"], "source byte range exceeds retained file")
    _require(not db.execute("SELECT 1 FROM records WHERE (native_payload IS NULL AND (typeof(source_byte_offset)!='integer' OR typeof(source_byte_length)!='integer' OR source_byte_offset<0 OR source_byte_length<0)) OR "
                           "(native_payload IS NOT NULL AND typeof(native_payload)!='blob') OR source_has_ordinal NOT IN (0,1) OR (source_has_ordinal=1 AND typeof(source_ordinal)!='integer') LIMIT 1").fetchone(), "invalid native payload reference or source ordinal")
    total_samples = 0
    for definition, channel in zip(layout.channels, stream.channels):
        prefix = f"c{definition['channel_id']}"
        for row in db.execute(f"SELECT DISTINCT {prefix}_profile,{prefix}_details FROM records WHERE {prefix}_sample_id IS NOT NULL"):
            profile = _profile(layout, *row, "sample")
            _sample_profile(profile, channel, definition)
            if "event_time_ns" in profile:
                _require(not db.execute(f"SELECT 1 FROM records WHERE {prefix}_profile IS ? AND {prefix}_details IS ? AND event_time_ns IS NOT ? LIMIT 1", (*row, profile["event_time_ns"])).fetchone(), "sample timestamp differs from source record")
        checks = [f"({prefix}_sample_id IS NOT NULL AND (typeof({prefix}_sample_id)!='integer' OR {prefix}_sample_id<1 OR {prefix}_changed IS NULL OR {prefix}_changed NOT IN (0,1,2)))",
                  _sql_value_error(prefix + "_native", definition["native_type"]), _sql_value_error(prefix + "_value", definition["value_type"]),
                  f"({prefix}_changed IN (0,2) AND {prefix}_value IS NOT NULL)",
                  f"({prefix}_sample_id IS NULL AND ({prefix}_native IS NOT NULL OR {prefix}_value IS NOT NULL OR {prefix}_changed IS NOT NULL OR {prefix}_profile IS NOT NULL OR {prefix}_details IS NOT NULL))"]
        _require(not db.execute(f"SELECT 1 FROM records WHERE {' OR '.join(checks)} LIMIT 1").fetchone(), f"invalid compact values: {channel.key}")
        for row in db.execute(f"SELECT * FROM records WHERE {prefix}_changed=2 AND {prefix}_sample_id IS NOT NULL"):
            _lazy(db, row, channel)
        for column, kind in ((prefix + "_native", definition["native_type"]), (prefix + "_value", definition["value_type"])):
            if kind.endswith("_array"):
                for row in db.execute(f"SELECT {column} FROM records WHERE {column} IS NOT NULL"):
                    _value(row[0], kind)
        for row in db.execute(f"SELECT DISTINCT r.record_profile,r.record_details FROM records r WHERE {prefix}_sample_id IS NOT NULL"):
            _require(_profile(layout, *row, "record")["parsing_status"] == "ok", "invalid source record has materialized channels")
        count, unique = db.execute(f"SELECT COUNT({prefix}_sample_id),COUNT(DISTINCT {prefix}_sample_id) FROM records").fetchone()
        _require(count == unique, "duplicate sample IDs within a compact channel")
        total_samples += count
    unions = " UNION ALL ".join(f"SELECT c{item['channel_id']}_sample_id id FROM records WHERE c{item['channel_id']}_sample_id IS NOT NULL" for item in layout.channels)
    if unions:
        _require(not db.execute(f"SELECT 1 FROM ({unions}) GROUP BY id HAVING COUNT(*)>1 LIMIT 1").fetchone(), "duplicate sample IDs across compact channels")
    indexes = {row[1] for row in db.execute("PRAGMA index_list(records)")}
    _require({"records_event_time", "records_receive_time"} <= indexes, "required compact time indexes missing")
    return total_samples


def _parquet_rows(path, stream, layout, sources):
    from .columnar import iter_physical_rows
    records = samples = 0
    minimum = maximum = None
    previous_record = previous_number = previous_sample = 0
    bounds = {name: None for name in ("min_event_time_ns", "max_event_time_ns", "min_receive_time_ns", "max_receive_time_ns")}
    checked_profiles = set()
    counters = Counter()
    for row in iter_physical_rows(path):
        _require(isinstance(row["record_id"], int) and row["record_id"] > previous_record, "Parquet record IDs not unique in acquisition order")
        previous_record = row["record_id"]
        for name in ("acquisition_time_ns", "event_time_ns", "receive_time_ns", "source_sequence"):
            if row[name] is not None:
                ensure_ns(row[name])
        for basis in ("event", "receive"):
            instant = row[basis + "_time_ns"]
            if instant is not None:
                for prefix, operation in (("min", min), ("max", max)):
                    key = prefix + "_" + basis + "_time_ns"
                    bounds[key] = instant if bounds[key] is None else operation(bounds[key], instant)
        number = row["acquisition_number"]
        ensure_ns(number)
        _require(number > previous_number, "Parquet acquisition numbers not unique in acquisition order")
        previous_number = number
        minimum = number if minimum is None else min(number, minimum)
        maximum = number if maximum is None else max(number, maximum)
        profile = _profile(layout, row["record_profile"], row.get("record_details"), "record")
        # Dictionary metadata was checked once; rare inline overrides still
        # receive full semantic validation without retaining per-record state.
        if row["record_profile"] is None:
            _record_profile(profile, stream)
        json.loads(row["source_timestamp"])
        provenance = _profile(layout, row["source_profile"], row.get("source_details"), "source")
        _require(row["source_has_ordinal"] in (0, 1) and (not row["source_has_ordinal"] or isinstance(row["source_ordinal"], int)), "invalid source ordinal")
        actual = sources.check(provenance)
        if row["native_payload"] is None:
            offset, length = row["source_byte_offset"], row["source_byte_length"]
            _require(isinstance(offset, int) and isinstance(length, int) and offset >= 0 and length >= 0 and actual is not None and offset + length <= actual["bytes"], "source byte range exceeds retained file")
        else:
            _require(isinstance(row["native_payload"], bytes), "inline native payload is not binary")
        row_ids = []
        for definition, channel in zip(layout.channels, stream.channels):
            prefix = f"c{definition['channel_id']}"
            sample_id = row[prefix + "_sample_id"]
            if sample_id is None:
                _require(all(row[prefix + suffix] is None for suffix in ("_native", "_value", "_changed", "_profile", "_details")), "absent sample contains hidden values or metadata")
                continue
            _require(profile["parsing_status"] == "ok", "invalid source record has materialized channels")
            _require(isinstance(sample_id, int) and sample_id > counters[prefix], "sample IDs not unique in acquisition order")
            counters[prefix] = sample_id
            row_ids.append(sample_id)
            details = _profile(layout, row[prefix + "_profile"], row.get(prefix + "_details"), "sample")
            profile_identity = (prefix, row[prefix + "_profile"])
            if profile_identity[1] is None or profile_identity not in checked_profiles:
                _sample_profile(details, channel, definition)
                if profile_identity[1] is not None:
                    checked_profiles.add(profile_identity)
            _require(details.get("event_time_ns", row["event_time_ns"]) == row["event_time_ns"], "sample timestamp differs from source record")
            _require(row[prefix + "_changed"] in (0, 1, 2), "invalid changed-value flag")
            _value(row[prefix + "_native"], definition["native_type"])
            _value(row[prefix + "_value"], definition["value_type"])
            _require(row[prefix + "_changed"] == 1 or row[prefix + "_value"] is None, "derived/unchanged value has redundant override")
            if row[prefix + "_changed"] == 2:
                _lazy(layout.db, row, channel)
            samples += 1
        if row_ids:
            _require(min(row_ids) > previous_sample and len(set(row_ids)) == len(row_ids), "duplicate or reordered sample IDs across Parquet events/channels")
            previous_sample = max(row_ids)
        records += 1
    from .columnar import parquet_metadata
    statistics = parquet_metadata(path)["statistics"]
    actual = dict(bounds, record_count=records, sample_count=samples)
    _require(statistics == actual, "Parquet footer statistics differ from physical records")
    return records, samples, minimum, maximum


def _legacy(db, stream, sources):
    channels = {channel.key: channel for channel in stream.channels}
    for row in db.execute("SELECT clock_id,acquisition_time_ns,event_time_ns,receive_time_ns,source_timestamp,source_provenance,diagnostics FROM records"):
        _require(row["clock_id"] == stream.clock_id, "record clock differs from frozen configuration")
        for name in ("acquisition_time_ns", "event_time_ns", "receive_time_ns"):
            if row[name] is not None:
                ensure_ns(row[name])
        sources.check(json.loads(row["source_provenance"]))
        json.loads(row["source_timestamp"])
        json.loads(row["diagnostics"])
    _require(not db.execute("SELECT 1 FROM samples s JOIN records r USING(record_id) WHERE r.parsing_status!='ok' OR s.event_time_ns IS NOT r.event_time_ns LIMIT 1").fetchone(), "invalid record/sample timestamp association")
    for row in db.execute("SELECT DISTINCT channel_key,calibration_revision FROM samples"):
        channel = channels.get(row["channel_key"])
        _require(channel is not None, "sample channel absent from frozen stream")
        _require(row["calibration_revision"] in (None, channel.calibration.revision if channel.calibration else None), "sample calibration revision mismatch")
    quality = db.execute("SELECT 1 FROM samples s LEFT JOIN (SELECT sample_id,MAX(flag) flag FROM qc_results GROUP BY sample_id) q USING(sample_id) WHERE q.flag IS NULL OR q.flag!=s.qc LIMIT 1").fetchone()
    _require(not quality, "stored legacy QC differs from individual test results")
    from .config import VALUE_TYPES
    for row in db.execute("SELECT DISTINCT value_type,native_type FROM samples"):
        for prefix, kind in (("value", row["value_type"]), ("native", row["native_type"])):
            _require(kind in VALUE_TYPES, "unsupported legacy sample type")
            column = prefix + ("_blob" if kind == "uint64" or kind.endswith("_array") else "_text" if kind == "text" else "_integer" if kind.startswith(("int", "uint")) else "_real")
            _require(not db.execute(f"SELECT 1 FROM samples WHERE {prefix}_type=? AND {_sql_value_error(column, kind)} LIMIT 1", (kind,)).fetchone(), "invalid legacy sample value")
    for row in db.execute("SELECT * FROM samples WHERE value_type GLOB '*_array' OR native_type GLOB '*_array' OR value_type='uint64' OR native_type='uint64'"):
        storage.decode_value(row)
        storage.decode_value(row, "native")


def validate_archive(root: str | Path) -> dict:
    root = Path(root).resolve()
    errors, warnings = [], []
    segments, sources, intervals, seen = 0, None, {}, set()
    try:
        current = load_config(root / "instruments.toml")
        digest = configuration_digest((root / "instruments.toml").read_bytes())
        _require((root / "revisions" / (digest + ".toml")).is_file(), "active configuration has no immutable revision")
        revisions = {}
        for path in sorted((root / "revisions").glob("*.toml")):
            _require(configuration_digest(path.read_bytes()) == path.stem, f"configuration revision checksum mismatch: {path.name}")
            config = load_config(path)
            check_identity_history(current, config)
            revisions[path.stem] = config
        sources = _Sources(root)
        catalog = {}
        if (root / "catalog.sqlite").exists():
            with storage.connect_read(root / "catalog.sqlite") as db:
                _require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "catalog SQLite integrity failed")
                catalog = {row["path"]: dict(row) for row in db.execute("SELECT * FROM segments")}
        else:
            warnings.append("Catalog missing; rebuild-index")
        paths = storage.segment_paths(root)
        for pending in (root / "streams").rglob("*.pending"):
            warnings.append(f"Unfinalized artifact ignored: {pending.relative_to(root)}")
        for path in paths:
            relative = path.relative_to(root).as_posix()
            segments += 1
            try:
                with storage.segment_connection(path) as db:
                    _require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite/metadata integrity failed")
                    _require(not db.execute("PRAGMA foreign_key_check").fetchone(), "foreign key violation")
                    rows = db.execute("SELECT * FROM segment_meta").fetchall()
                    _require(len(rows) == 1, "segment must have exactly one metadata row")
                    meta = dict(rows[0])
                    UUID(meta["segment_uuid"])
                    _require(meta["segment_uuid"] not in seen, "duplicate segment UUID")
                    seen.add(meta["segment_uuid"])
                    config = revisions[meta["config_digest"]]
                    stream = config.streams()[meta["stream_key"]]
                    instrument = config.instrument_for_stream(stream.key)
                    for key, expected in (("stream_uuid", stream.uuid), ("device_uuid", instrument.device_uuid), ("installation_uuid", instrument.installation_uuid), ("instrument_key", instrument.key)):
                        _require(meta[key] == str(expected), f"{key} differs from immutable configuration")
                    if compact.is_compact(db):
                        layout = _metadata(db, stream, sources)
                        _require(str(layout.device_uuid) == str(instrument.device_uuid), "compact lazy calibration device differs from immutable configuration")
                        if path.suffix == ".parquet":
                            count, sample_count, minimum, maximum = _parquet_rows(path, stream, layout, sources)
                        else:
                            sample_count = _sqlite_compact(db, stream, layout, sources)
                            minimum, maximum, count = db.execute("SELECT MIN(acquisition_number),MAX(acquisition_number),COUNT(*) FROM records").fetchone()
                    else:
                        _legacy(db, stream, sources)
                        minimum, maximum, count = db.execute("SELECT MIN(acquisition_number),MAX(acquisition_number),COUNT(*) FROM records").fetchone()
                    if count:
                        intervals.setdefault(stream.key, []).append((minimum, maximum, relative))
                actual = storage.segment_info(root, path, checksum=True)
                if meta["sealed"]:
                    sidecar = Path(str(path) + ".sha256")
                    _require(sidecar.is_file() and sidecar.read_text().strip() == actual["checksum"], "sealed checksum missing or mismatched")
                    _require(not Path(str(path) + "-wal").exists() or Path(str(path) + "-wal").stat().st_size == 0, "sealed segment depends on WAL")
                    if relative in catalog:
                        _require(catalog[relative]["checksum"] == actual["checksum"], "catalog checksum mismatch")
                else:
                    warnings.append(f"Active segment: {relative}; seal before copying")
                if relative not in catalog:
                    warnings.append(f"Catalog entry missing: {relative}; rebuild-index")
                elif any(catalog[relative].get(key) != value for key, value in actual.items()):
                    warnings.append(f"Catalog entry stale: {relative}; rebuild-index")
            except (ValueError, OSError, KeyError, TypeError, sqlite3.DatabaseError, struct.error) as exc:
                errors.append(f"{relative}: {exc}")
        for records in intervals.values():
            maximum = None
            for left, right, relative in sorted(records):
                _require(maximum is None or left > maximum, f"{relative}: duplicate or overlapping acquisition numbers across segments")
                maximum = right if maximum is None else max(right, maximum)
        actual_paths = {path.relative_to(root).as_posix() for path in paths}
        for relative in catalog:
            storage.safe_path(root, relative)
            _require(relative in actual_paths, f"catalog references missing segment: {relative}")
    except (ValueError, OSError, KeyError, TypeError, sqlite3.DatabaseError) as exc:
        errors.append(str(exc))
    return {"valid": not errors, "errors": errors, "warnings": warnings, "segments": segments,
            "source_files_verified": len(sources.verified) if sources else 0,
            "qc_policy": "compact QC derived at retrieval from immutable configuration; legacy QC retained"}
