"""Compact event rows with lossless v0.1 logical record/sample adapters.

One wide row represents one acquisition event. Channel columns hold typed native
values, changed derived values and IDs. Repeated metadata is dictionary coded;
QC is computed at retrieval from immutable channel definitions; no sample or per-test child rows are stored. Transactions
belong to the caller. Migration writes a new destination and never edits source.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import json
import itertools
from pathlib import Path
import sqlite3
import struct
from typing import Any, Iterator

from . import storage
from .config import Channel
from .calibration import apply

FORMAT_VERSION = "0.2.0"
RECORD_FIELDS = (
    "record_id", "acquisition_number", "acquisition_time_ns", "event_time_ns",
    "receive_time_ns", "source_timestamp", "source_sequence", "clock_id",
    "timestamp_basis", "timestamp_uncertainty_ns", "native_payload",
    "payload_encoding", "source_provenance", "parsing_status", "diagnostics",
)
PROFILE_FIELDS = ("clock_id", "timestamp_basis", "timestamp_uncertainty_ns",
                  "payload_encoding", "parsing_status", "diagnostics")
SAMPLE_FIELDS = ("value_type", "native_type", "calibration_revision", "processing_version")


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _sql_type(kind: str) -> str:
    if kind.endswith("_array") or kind == "uint64":
        return "BLOB"
    if kind == "text":
        return "TEXT"
    if kind.startswith(("int", "uint")):
        return "INTEGER"
    return "REAL"


def is_compact(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compact_channels'").fetchone() is not None


def create_schema(db: sqlite3.Connection, config, stream_key: str) -> None:
    """Create a compact schema for exactly one immutable stream revision.

    segment_meta retains the v0.1 schema and is populated by the caller. Native
    payloads default to inline bytes. Source references require explicit byte
    offsets/lengths and are resolved by the archive layer, not this codec.
    """
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='records'").fetchone():
        raise ValueError("Destination already has records")
    stream = config.streams()[stream_key]
    native_types = dict(stream.parser.types)
    native_types.update({field.name: field.type + ("_array" if field.count > 1 else "")
                         for field in stream.parser.fields})
    definitions = []
    for number, channel in enumerate(stream.channels):
        native_type = native_types.get(channel.input_field, channel.value_type)
        value_type = channel.value_type
        if channel.calibration and channel.calibration.method != "identity":
            value_type = "float64_array" if value_type.endswith("_array") else "float64"
        definitions.append({"channel_id": number, "channel_key": channel.key,
                            "native_type": native_type, "value_type": value_type})
    # Static SQL identifiers come only from generated integer channel IDs.
    columns = []
    for channel in definitions:
        prefix = f"c{channel['channel_id']}"
        columns += [f"{prefix}_sample_id INTEGER", f"{prefix}_native {_sql_type(channel['native_type'])}",
                    f"{prefix}_value {_sql_type(channel['value_type'])}",
                    f"{prefix}_changed INTEGER CHECK({prefix}_changed IN (0,1,2))",
                    f"{prefix}_profile INTEGER REFERENCES compact_dictionary(dictionary_id)",
                    f"{prefix}_details TEXT"]
    segment_schema = storage.SCHEMA.split("CREATE TABLE records", 1)[0]
    db.execute(segment_schema.strip().rstrip(";"))
    db.execute("CREATE TABLE compact_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
    db.execute("CREATE TABLE compact_channels(channel_id INTEGER PRIMARY KEY,channel_key TEXT NOT NULL UNIQUE,native_type TEXT NOT NULL,value_type TEXT NOT NULL)")
    db.execute("""CREATE TABLE compact_dictionary(dictionary_id INTEGER PRIMARY KEY,
                   kind TEXT NOT NULL,payload TEXT NOT NULL,UNIQUE(kind,payload))""")
    db.execute("CREATE TABLE compact_counters(name TEXT PRIMARY KEY,value INTEGER NOT NULL)")
    db.execute("INSERT INTO compact_counters VALUES ('sample_id',0)")
    db.execute("INSERT INTO compact_meta VALUES ('format_version',?)", (FORMAT_VERSION,))
    db.execute("INSERT INTO compact_meta VALUES ('stream_key',?)", (stream_key,))
    db.execute("INSERT INTO compact_meta VALUES ('device_uuid',?)", (str(config.instrument_for_stream(stream_key).device_uuid),))
    db.execute("INSERT INTO compact_meta VALUES ('record_defaults',?)", (_json({
        "clock_id": stream.clock_id, "timestamp_basis": stream.timestamp_basis,
        "timestamp_uncertainty_ns": stream.timestamp_uncertainty_ns,
        "payload_encoding": "utf-8", "parsing_status": "ok", "diagnostics": "[]"}),))
    db.execute("INSERT INTO compact_meta VALUES ('channel_definitions',?)", (_json({channel.key: channel.model_dump(mode="json") for channel in stream.channels}),))
    for definition in definitions:
        db.execute("INSERT INTO compact_channels VALUES (?,?,?,?)", tuple(definition.values()))
    db.execute("""CREATE TABLE records (
        record_id INTEGER PRIMARY KEY,acquisition_number INTEGER NOT NULL UNIQUE,
        acquisition_time_ns INTEGER NOT NULL,event_time_ns INTEGER,receive_time_ns INTEGER,
        source_timestamp TEXT,source_sequence INTEGER,native_payload BLOB,
        source_byte_offset INTEGER,source_byte_length INTEGER,
        record_profile INTEGER REFERENCES compact_dictionary(dictionary_id),record_details TEXT,
        source_profile INTEGER REFERENCES compact_dictionary(dictionary_id),source_details TEXT,
        source_ordinal INTEGER,source_has_ordinal INTEGER NOT NULL CHECK(source_has_ordinal IN (0,1))
        """ + ("," + ",".join(columns) if columns else "") + ")")
    db.execute("CREATE INDEX records_event_time ON records(event_time_ns)")
    db.execute("CREATE INDEX records_receive_time ON records(receive_time_ns)")
    _layout.cache_clear()


class _Layout:
    def __init__(self, db):
        self.db = db
        self.channels = [dict(zip(("channel_id", "channel_key", "native_type", "value_type"), row))
                         for row in db.execute("SELECT channel_id,channel_key,native_type,value_type FROM compact_channels ORDER BY channel_id")]
        self.by_key = {channel["channel_key"]: channel for channel in self.channels}
        self.defaults = json.loads(db.execute("SELECT value FROM compact_meta WHERE key='record_defaults'").fetchone()[0])
        self.definitions = {key: Channel.model_validate(value) for key, value in json.loads(db.execute("SELECT value FROM compact_meta WHERE key='channel_definitions'").fetchone()[0]).items()}
        device = db.execute("SELECT value FROM compact_meta WHERE key='device_uuid'").fetchone()
        self.device_uuid = device[0] if device is not None else None
        self.committed_dictionary_id = 0
        self.ids: dict[tuple[str, str], int] = {}
        self.payloads: dict[int, Any] = {}

    def refresh_committed(self):
        if self.db.in_transaction:
            return
        # Promote only committed entries; newly inserted IDs cannot leak across
        # rollback. This also avoids one metadata query per channel/event.
        for row in self.db.execute("SELECT dictionary_id,kind,payload FROM compact_dictionary WHERE dictionary_id>? ORDER BY dictionary_id", (self.committed_dictionary_id,)):
            self.ids[(row[1], row[2])] = row[0]
            self.committed_dictionary_id = row[0]

    def intern(self, kind: str, value: Any) -> tuple[int | None, str | None]:
        payload = _json(value)
        key = kind, payload
        if key in self.ids:
            return self.ids[key], None
        # Only cache IDs observed outside transactions. A later rollback cannot
        # invalidate those entries. Uncommitted inserts are deliberately uncached.
        committed = not self.db.in_transaction
        row = self.db.execute("SELECT dictionary_id FROM compact_dictionary WHERE kind=? AND payload=?", key).fetchone()
        if row is None:
            # Keep Parquet metadata bounded even when every diagnostic or
            # sample metadata override differs. Uncommon profiles remain inline event data.
            maximum = 4096 if kind == "source" else 256
            count = self.db.execute("SELECT COUNT(*) FROM compact_dictionary WHERE kind=?", (kind,)).fetchone()[0]
            if count >= maximum:
                return None, payload
            result = self.db.execute("INSERT INTO compact_dictionary(kind,payload) VALUES (?,?)", key)
            return result.lastrowid, None
        if committed:
            if len(self.ids) >= 8192:
                self.ids.clear()
            self.ids[key] = row[0]
        return row[0], None

    def lookup(self, dictionary_id: int | None, details: str | None = None):
        if dictionary_id is None:
            if details is None:
                raise ValueError("Missing compact metadata reference and inline details")
            return json.loads(details)
        if dictionary_id in self.payloads:
            return self.payloads[dictionary_id]
        row = self.db.execute("SELECT payload FROM compact_dictionary WHERE dictionary_id=?", (dictionary_id,)).fetchone()
        if row is None:
            raise ValueError(f"Missing compact dictionary entry {dictionary_id}")
        value = json.loads(row[0])
        if not self.db.in_transaction:
            if len(self.payloads) >= 8192:
                self.payloads.clear()
            self.payloads[dictionary_id] = value
        return value


@lru_cache(maxsize=16)
def _layout(db) -> _Layout:
    # Bounded connection cache also bounds metadata retained after close. No
    # dictionary entry created inside a transaction is cached across rollback.
    return _Layout(db)


def load_schema(db) -> dict:
    """Return plain metadata suitable for portable container formats."""
    layout = _layout(db)
    return {"format_version": FORMAT_VERSION, "channels": [dict(c) for c in layout.channels],
            "record_defaults": dict(layout.defaults),
            "dictionary": [dict(zip(("dictionary_id", "kind", "payload"), row))
                           for row in db.execute("SELECT dictionary_id,kind,payload FROM compact_dictionary ORDER BY dictionary_id")],
            "tables": [{"name": name, "sql": sql,
                        "rows": [list(row) for row in db.execute(f"SELECT * FROM {name}")]}
                       for name, sql in db.execute("""SELECT name,sql FROM sqlite_master
                           WHERE type='table' AND name IN ('segment_meta','compact_meta',
                               'compact_channels','compact_dictionary','compact_counters')
                           ORDER BY name""")]}


def _cell(sample: dict, prefix: str, kind: str):
    column = "blob" if kind.endswith("_array") or kind == "uint64" else (
        "text" if kind == "text" else "integer" if kind.startswith(("int", "uint")) else "real")
    return sample.get(f"{prefix}_{column}")


def _equal(left, right) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return struct.pack("<d", left) == struct.pack("<d", right)
    return type(left) is type(right) and left == right


def insert_record(db, record_dict: dict, samples: list[dict], qc_results: dict | None = None) -> int:
    """Insert one event without committing; preserve supplied record/sample IDs.

    Samples use v0.1 storage columns. Supplied QC is deliberately not stored;
    retrieval computes the current stateless policy from immutable definitions.
    Omitted sample IDs are allocated transactionally. Missing samples remain
    distinct from absent samples (which have no cN_sample_id).
    """
    layout = _layout(db)
    layout.refresh_committed()
    record = dict(record_dict)
    provenance = record.get("source_provenance", "{}")
    provenance = json.loads(provenance) if isinstance(provenance, str) else dict(provenance)
    ordinal = provenance.get("ordinal")
    has_ordinal = isinstance(ordinal, int) and not isinstance(ordinal, bool)
    if has_ordinal:
        provenance = dict(provenance)
        del provenance["ordinal"]
    offset, length = record.get("source_byte_offset"), record.get("source_byte_length")
    if record.get("native_payload") is None:
        if (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
                or not isinstance(length, int) or isinstance(length, bool) or length < 0
                or not provenance.get("retained_path")):
            raise ValueError("A referenced payload requires retained_path and nonnegative byte offset/length")
    profile = {field: record.get(field, layout.defaults[field]) for field in PROFILE_FIELDS}
    data = {key: record.get(key) for key in ("record_id", "acquisition_number", "acquisition_time_ns",
            "event_time_ns", "receive_time_ns", "source_timestamp", "source_sequence", "native_payload")}
    record_profile, record_details = layout.intern("record", profile)
    source_profile, source_details = layout.intern("source", provenance)
    data.update(source_byte_offset=offset, source_byte_length=length,
                record_profile=record_profile, record_details=record_details,
                source_profile=source_profile, source_details=source_details,
                source_ordinal=ordinal if has_ordinal else None, source_has_ordinal=int(has_ordinal))
    explicit_ids = [sample["sample_id"] for sample in samples if sample.get("sample_id") is not None]
    missing_ids = sum(sample.get("sample_id") is None for sample in samples)
    next_id = 0
    if samples:
        last = db.execute("""UPDATE compact_counters SET value=MAX(value,?)+?
                             WHERE name='sample_id' RETURNING value""",
                          (max(explicit_ids, default=0), missing_ids)).fetchone()[0]
        next_id = last - missing_ids + 1
    seen = set()
    for sample in samples:
        key = sample["channel_key"]
        if key in seen:
            raise ValueError(f"Duplicate sample channel: {key}")
        seen.add(key)
        channel = layout.by_key.get(key)
        if channel is None:
            raise ValueError(f"Channel absent from compact stream: {key}")
        prefix = f"c{channel['channel_id']}"
        sample_id = sample.get("sample_id")
        if sample_id is None:
            sample_id, next_id = next_id, next_id + 1
        metadata = {field: sample.get(field) for field in SAMPLE_FIELDS}
        metadata["value_type"] = sample.get("value_type", channel["value_type"])
        metadata["native_type"] = sample.get("native_type", channel["native_type"])
        metadata["processing_version"] = sample.get("processing_version", storage.VERSION)
        if sample.get("event_time_ns", record.get("event_time_ns")) != record.get("event_time_ns"):
            metadata["event_time_ns"] = sample["event_time_ns"]
        native = _cell(sample, "native", metadata["native_type"])
        value = _cell(sample, "value", metadata["value_type"])
        changed = int(metadata["native_type"] != metadata["value_type"] or not _equal(native, value))
        definition = layout.definitions[key]
        if (changed and definition.calibration is not None and layout.device_uuid is not None
                and metadata["native_type"] == channel["native_type"]
                and metadata["value_type"] == channel["value_type"]):
            expected, revision = _derive(layout, key, native, metadata,
                metadata.get("event_time_ns", record.get("event_time_ns")))
            # Materialized custom processing remains authoritative unless the
            # frozen deterministic transform reproduces the exact typed cell.
            if revision == metadata["calibration_revision"] and _equal(expected, value):
                changed = 2
        sample_profile, sample_details = layout.intern("sample", metadata)
        data.update({f"{prefix}_sample_id": sample_id, f"{prefix}_native": native,
                     f"{prefix}_value": value if changed == 1 else None, f"{prefix}_changed": changed,
                     f"{prefix}_profile": sample_profile,
                     f"{prefix}_details": sample_details})
    columns = list(data)
    result = db.execute(f"INSERT INTO records ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", list(data.values()))
    return result.lastrowid


def decode_record(db, row) -> dict:
    """Decode one physical event row to the v0.1 record column contract."""
    row = dict(row)
    layout = _layout(db)
    profile = layout.lookup(row["record_profile"], row.get("record_details"))
    provenance = dict(layout.lookup(row["source_profile"], row.get("source_details")))
    if row["source_has_ordinal"]:
        provenance["ordinal"] = row["source_ordinal"]
    result = {key: row.get(key) for key in RECORD_FIELDS if key not in PROFILE_FIELDS and key != "source_provenance"}
    result.update(profile, source_provenance=json.dumps(provenance, allow_nan=False))
    if row.get("source_byte_offset") is not None or row.get("source_byte_length") is not None:
        result.update(source_byte_offset=row["source_byte_offset"], source_byte_length=row["source_byte_length"])
    return result


def _flat_value(value, kind: str, prefix: str) -> dict:
    result = {f"{prefix}_{column}": None for column in ("integer", "real", "text", "blob")}
    column = "blob" if kind.endswith("_array") or kind == "uint64" else (
        "text" if kind == "text" else "integer" if kind.startswith(("int", "uint")) else "real")
    result[f"{prefix}_{column}"] = value
    return result


def _derive(layout, key: str, native, metadata: dict, event_time_ns):
    native_row = {"native_type": metadata["native_type"], **_flat_value(native, metadata["native_type"], "native")}
    value, revision, _ = apply(storage.decode_value(native_row, "native"), layout.definitions[key],
                               layout.device_uuid, event_time_ns)
    encoded = storage.encode_value(value, metadata["value_type"])
    value_row = dict(zip(("value_type", "value_integer", "value_real", "value_text", "value_blob"), encoded))
    return _cell(value_row, "value", metadata["value_type"]), revision


def decode_samples(db, row, channel_keys=None) -> Iterator[dict]:
    """Reconstruct samples and evaluate stateless QC at retrieval."""
    from .qc import evaluate_sample
    row = dict(row)
    layout = _layout(db)
    selected = set(channel_keys) if channel_keys is not None else None
    for channel in layout.channels:
        if selected is not None and channel["channel_key"] not in selected:
            continue
        prefix = f"c{channel['channel_id']}"
        if row[f"{prefix}_sample_id"] is None:
            continue
        metadata = dict(layout.lookup(row[f"{prefix}_profile"], row.get(f"{prefix}_details")))
        native = row[f"{prefix}_native"]
        mode = row[f"{prefix}_changed"]
        value = row[f"{prefix}_value"] if mode == 1 else native
        if mode == 2:
            value, revision = _derive(layout, channel["channel_key"], native, metadata,
                                     metadata.get("event_time_ns", row["event_time_ns"]))
            if revision != metadata["calibration_revision"]:
                raise ValueError("Lazy calibration revision differs from recorded applicability")
        sample = {key: metadata[key] for key in SAMPLE_FIELDS}
        sample.update(sample_id=row[f"{prefix}_sample_id"], record_id=row["record_id"],
                      channel_key=channel["channel_key"],
                      event_time_ns=metadata.get("event_time_ns", row["event_time_ns"]),
                      acquisition_number=row["acquisition_number"],
                      acquisition_time_ns=row["acquisition_time_ns"], receive_time_ns=row["receive_time_ns"])
        sample.update(_flat_value(value, metadata["value_type"], "value"),
                      **_flat_value(native, metadata["native_type"], "native"))
        flag, results = evaluate_sample(layout.definitions[channel["channel_key"]], storage.decode_value(sample))
        sample.update(qc=flag, qc_results=results, qc_evaluation_state="not_evaluated" if flag == 2 else "evaluated")
        yield sample


def _record_query(db, *, channel_keys=None, start=None, end=None, time_basis="event",
                  max_record_id=None, reverse=False, limit=None, offset=0):
    if time_basis not in ("event", "receive"):
        raise ValueError("time_basis must be 'event' or 'receive'")
    if offset < 0 or (limit is not None and limit < 0):
        raise ValueError("limit and offset must be nonnegative")
    where, arguments = [], []
    for operator, value in ((">=", start), ("<", end)):
        if value is not None:
            where.append(f"{time_basis}_time_ns{operator}?")
            arguments.append(value)
    if max_record_id is not None:
        where.append("record_id<=?")
        arguments.append(max_record_id)
    if channel_keys is not None:
        channels = _layout(db).by_key
        selected = [channels[key] for key in channel_keys if key in channels]
        where.append("(" + " OR ".join(f"c{c['channel_id']}_sample_id IS NOT NULL" for c in selected) + ")" if selected else "0")
    direction = "DESC" if reverse else "ASC"
    query = "SELECT * FROM records" + (" WHERE " + " AND ".join(where) if where else "")
    query += f" ORDER BY {time_basis}_time_ns {direction},acquisition_number {direction}"
    if limit is not None or offset:
        query += " LIMIT ? OFFSET ?"
        arguments += [-1 if limit is None else limit, offset]
    return db.execute(query, arguments)


def iter_records(db, *, start=None, end=None, time_basis="event", max_record_id=None,
                 reverse=False, limit=None, offset=0) -> Iterator[dict]:
    for row in _record_query(db, start=start, end=end, time_basis=time_basis,
                             max_record_id=max_record_id, reverse=reverse, limit=limit, offset=offset):
        if not isinstance(row, (sqlite3.Row, dict)):
            raise ValueError("Set SQLite row_factory=sqlite3.Row before decoding compact rows")
        yield decode_record(db, row)


def iter_samples(db, channel_keys=None, start=None, end=None, time_basis="event", max_record_id=None,
                 reverse=False, limit=None, offset=0) -> Iterator[dict]:
    """Select event rows before decoding; one selected channel supports sample pagination.

    With multiple channels, limit/offset count event rows. Archive channel
    queries pass exactly one channel so each selected event is one sample.
    """
    selected = list(channel_keys) if channel_keys is not None else None
    for row in _record_query(db, channel_keys=selected, start=start, end=end,
                             time_basis=time_basis, max_record_id=max_record_id,
                             reverse=reverse, limit=limit, offset=offset):
        yield from decode_samples(db, row, selected)

def segment_stats(db) -> dict:
    channels = _layout(db).channels
    sample_count = "+".join(f"COUNT(c{channel['channel_id']}_sample_id)" for channel in channels) or "0"
    row = db.execute(f"""SELECT MIN(event_time_ns),MAX(event_time_ns),
        MIN(receive_time_ns),MAX(receive_time_ns),COUNT(*),{sample_count} FROM records""").fetchone()
    return dict(zip(("min_event_time_ns", "max_event_time_ns", "min_receive_time_ns",
                     "max_receive_time_ns", "record_count", "sample_count"), row))


def migrate_segment(source_path, destination_path, config, *, batch_size=1000) -> dict:
    """Stream v0.1 records/samples into a fresh compact file; source is read-only."""
    source_path, destination_path = Path(source_path).resolve(), Path(destination_path).resolve()
    if source_path == destination_path or destination_path.exists():
        raise ValueError("Migration requires a new destination path")
    if not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    with storage.connect_read(source_path) as source, closing(sqlite3.connect(destination_path)) as target:
        target.row_factory = sqlite3.Row
        target.execute("PRAGMA foreign_keys=ON")
        meta = dict(source.execute("SELECT * FROM segment_meta").fetchone())
        create_schema(target, config, meta["stream_key"])
        fields = list(meta)
        target.execute(f"INSERT INTO segment_meta ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})", list(meta.values()))
        target.commit()
        # One ordered sample cursor avoids per-record/per-sample lookups.
        groups = iter(itertools.groupby(source.execute(
            "SELECT * FROM samples ORDER BY record_id,sample_id"), key=lambda row: row["record_id"]))
        pending = next(groups, None)
        count = 0
        for record in source.execute("SELECT * FROM records ORDER BY record_id"):
            samples = []
            if pending is not None and pending[0] == record["record_id"]:
                samples = [dict(row) for row in pending[1]]
                pending = next(groups, None)
            insert_record(target, dict(record), samples)
            count += 1
            if count % batch_size == 0:
                target.commit()
        target.commit()
        return segment_stats(target)


def create_metadata_connection(metadata_dict: dict) -> sqlite3.Connection:
    """Load whitelisted Parquet metadata into a read-only in-memory decoder.

    SQL supplied by a file is compared with known declarations and never
    executed. No records or arbitrary application tables can be reconstructed.
    """
    schemas = {
        "segment_meta": storage.SCHEMA.split("CREATE TABLE records", 1)[0].strip().rstrip(";"),
        "compact_meta": "CREATE TABLE compact_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)",
        "compact_channels": "CREATE TABLE compact_channels(channel_id INTEGER PRIMARY KEY,channel_key TEXT NOT NULL UNIQUE,native_type TEXT NOT NULL,value_type TEXT NOT NULL)",
        "compact_dictionary": """CREATE TABLE compact_dictionary(dictionary_id INTEGER PRIMARY KEY,
                   kind TEXT NOT NULL,payload TEXT NOT NULL,UNIQUE(kind,payload))""",
        "compact_counters": "CREATE TABLE compact_counters(name TEXT PRIMARY KEY,value INTEGER NOT NULL)",
    }
    supplied = metadata_dict.get("tables")
    if not isinstance(supplied, list):
        raise ValueError("Compact metadata requires a table list")
    names = [table.get("name") for table in supplied]
    if len(set(names)) != len(names) or set(names) != set(schemas):
        raise ValueError("Unexpected or missing compact metadata tables")
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        for table in supplied:
            name = table["name"]
            expected_sql = schemas[name]
            if "".join(str(table.get("sql", "")).split()).casefold() != "".join(expected_sql.split()).casefold():
                raise ValueError(f"Unexpected compact metadata schema: {name}")
            db.execute(expected_sql)
            width = len(db.execute(f"PRAGMA table_info({name})").fetchall())
            for row in table.get("rows", []):
                if not isinstance(row, (list, tuple)) or len(row) != width:
                    raise ValueError(f"Invalid compact metadata row: {name}")
                db.execute(f"INSERT INTO {name} VALUES ({','.join('?' for _ in range(width))})", row)
        db.commit()
        # Validate definitions now rather than deferring a malformed footer to
        # an arbitrary scientific query. Query-only protects cached metadata.
        _layout(db)
        db.execute("PRAGMA query_only=ON")
        return db
    except BaseException:
        db.close()
        raise
