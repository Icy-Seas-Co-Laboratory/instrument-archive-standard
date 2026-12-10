"""SQLite segments and a rebuildable catalog. All reader connections are read-only."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import struct
import tomllib
import heapq
from collections import OrderedDict
from contextlib import contextmanager, closing
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

VERSION = "0.2.0"
MAX_RESULTS = 10000
SCHEMA = """
CREATE TABLE segment_meta (
 segment_uuid TEXT PRIMARY KEY, stream_key TEXT NOT NULL, stream_uuid TEXT NOT NULL,
 instrument_key TEXT NOT NULL, device_uuid TEXT NOT NULL, installation_uuid TEXT NOT NULL,
 config_digest TEXT NOT NULL, created_time_ns INTEGER NOT NULL,
 acquisition_started_ns INTEGER NOT NULL, sealed INTEGER NOT NULL CHECK(sealed IN (0,1)),
 processing_version TEXT NOT NULL
);
CREATE TABLE records (
 record_id INTEGER PRIMARY KEY, acquisition_number INTEGER NOT NULL UNIQUE,
 acquisition_time_ns INTEGER NOT NULL, event_time_ns INTEGER, receive_time_ns INTEGER,
 source_timestamp TEXT, source_sequence INTEGER, clock_id TEXT NOT NULL,
 timestamp_basis TEXT NOT NULL, timestamp_uncertainty_ns INTEGER,
 native_payload BLOB NOT NULL, payload_encoding TEXT NOT NULL,
 source_provenance TEXT NOT NULL, parsing_status TEXT NOT NULL,
 diagnostics TEXT NOT NULL
);
CREATE TABLE samples (
 sample_id INTEGER PRIMARY KEY, record_id INTEGER NOT NULL REFERENCES records(record_id),
 channel_key TEXT NOT NULL, event_time_ns INTEGER, value_type TEXT NOT NULL,
 value_integer INTEGER, value_real REAL, value_text TEXT, value_blob BLOB,
 native_type TEXT NOT NULL, native_integer INTEGER, native_real REAL, native_text TEXT, native_blob BLOB,
 qc INTEGER NOT NULL CHECK(qc IN (1,2,3,4,9)), qc_evaluation_state TEXT NOT NULL,
 calibration_revision TEXT, processing_version TEXT NOT NULL,
 UNIQUE(record_id,channel_key)
);
CREATE TABLE qc_results (
 sample_id INTEGER NOT NULL REFERENCES samples(sample_id), test_identifier TEXT NOT NULL,
 flag INTEGER NOT NULL CHECK(flag IN (1,2,3,4,9)), reason TEXT,
 PRIMARY KEY(sample_id,test_identifier)
);
CREATE INDEX records_event_time ON records(event_time_ns);
CREATE INDEX records_receive_time ON records(receive_time_ns);
CREATE INDEX samples_channel_time ON samples(channel_key,event_time_ns);
"""
CATALOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS segments (
 path TEXT PRIMARY KEY, segment_uuid TEXT NOT NULL UNIQUE, stream_key TEXT NOT NULL,
 stream_uuid TEXT NOT NULL, instrument_key TEXT NOT NULL, device_uuid TEXT NOT NULL,
 installation_uuid TEXT NOT NULL, config_digest TEXT NOT NULL,
 min_event_time_ns INTEGER, max_event_time_ns INTEGER,
 min_receive_time_ns INTEGER, max_receive_time_ns INTEGER,
 record_count INTEGER NOT NULL, sample_count INTEGER NOT NULL, sealed INTEGER NOT NULL,
 checksum TEXT, created_time_ns INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS segments_stream_event ON segments(stream_key,min_event_time_ns,max_event_time_ns);
CREATE INDEX IF NOT EXISTS segments_receive ON segments(min_receive_time_ns,max_receive_time_ns);
"""
ARRAY_FORMATS = {"float64": "d", "float32": "f", "int64": "q", "int32": "i", "int16": "h", "int8": "b", "uint64": "Q", "uint32": "I", "uint16": "H", "uint8": "B"}


def safe_path(root: Path, relative: str | Path) -> Path:
    root = Path(root).resolve()
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"Unsafe archive path: {relative}")
    result = (root / relative).resolve()
    if not result.is_relative_to(root):
        raise ValueError(f"Path escapes archive: {relative}")
    return result


@contextmanager
def connect_read(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        yield connection
    finally:
        connection.close()


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@lru_cache(maxsize=128)
def _load_revision(path: Path, digest: str, modified_ns: int, size: int):
    from .config import Config, configuration_digest
    data = path.read_bytes()
    if configuration_digest(data) != digest:
        raise ValueError(f"configuration revision checksum mismatch: {digest}")
    return Config.model_validate(tomllib.loads(data.decode("utf-8")))


def load_revision(root: Path, digest: str):
    """Validate exact revision bytes before using units or calibration metadata."""
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid configuration digest")
    path = safe_path(root, f"revisions/{digest}.toml")
    stat = path.stat()
    return _load_revision(path, digest, stat.st_mtime_ns, stat.st_size)


def encode_value(value: Any, declared_type: str) -> tuple:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return (declared_type, None, None, None, None)
    if declared_type.endswith("_array"):
        if any(item is None or (isinstance(item, float) and not math.isfinite(item)) for item in value):
            return (declared_type, None, None, None, None)
        base = declared_type.removesuffix("_array")
        return (declared_type, None, None, None, struct.pack("<" + ARRAY_FORMATS[base] * len(value), *value))
    if declared_type == "text":
        return (declared_type, None, None, str(value), None)
    if declared_type.startswith(("int", "uint")):
        if declared_type == "uint64":
            return (declared_type, None, None, None, struct.pack("<Q", value))
        return (declared_type, int(value), None, None, None)
    return (declared_type, None, float(value), None, None)


def decode_value(row: dict | sqlite3.Row, prefix: str = "value") -> Any:
    kind = row[f"{prefix}_type"] if prefix == "value" else row["native_type"]
    if kind.endswith("_array"):
        blob = row[f"{prefix}_blob"]
        if blob is None:
            return None
        fmt = ARRAY_FORMATS[kind.removesuffix("_array")]
        return list(struct.unpack("<" + fmt * (len(blob) // struct.calcsize(fmt)), blob))
    if kind == "text":
        return row[f"{prefix}_text"]
    if kind.startswith(("int", "uint")):
        if kind == "uint64":
            blob = row[f"{prefix}_blob"]
            return struct.unpack("<Q", blob)[0] if blob is not None else None
        return row[f"{prefix}_integer"]
    return row[f"{prefix}_real"]


def segment_info(root: Path, path: Path, *, checksum: bool = False) -> dict:
    path = safe_path(root, path.relative_to(root))
    if path.suffix == '.parquet':
        from .columnar import parquet_metadata
        data = parquet_metadata(path)
        table = next(t for t in data['tables'] if t['name'] == 'segment_meta')
        # The export preserves SQLite declarations and rows; no executable
        # instrument/parser code is needed to discover a sealed segment.
        with segment_connection(path) as db:
            meta = dict(db.execute('SELECT * FROM segment_meta').fetchone())
        stats = data['statistics']
        result = {k: meta[k] for k in ('segment_uuid', 'stream_key', 'stream_uuid', 'instrument_key',
                                     'device_uuid', 'installation_uuid', 'config_digest', 'sealed', 'created_time_ns')}
        result.update(stats, path=path.relative_to(root).as_posix(), checksum=None)
        sidecar = Path(str(path) + '.sha256')
        result['checksum'] = digest_file(path) if checksum or not sidecar.exists() else sidecar.read_text().strip()
        return result
    with connect_read(path) as db:
        meta = dict(db.execute("SELECT * FROM segment_meta").fetchone())
        from .compact import is_compact, segment_stats
        if is_compact(db):
            stats = segment_stats(db)
        else:
            stats = dict(db.execute("""SELECT MIN(event_time_ns) min_event_time_ns,
                MAX(event_time_ns) max_event_time_ns, MIN(receive_time_ns) min_receive_time_ns,
                MAX(receive_time_ns) max_receive_time_ns, COUNT(*) record_count FROM records""").fetchone())
            stats["sample_count"] = db.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
    result = {k: meta[k] for k in ("segment_uuid", "stream_key", "stream_uuid", "instrument_key", "device_uuid", "installation_uuid", "config_digest", "sealed", "created_time_ns")}
    result.update(stats, path=path.relative_to(root).as_posix(), checksum=None)
    if meta["sealed"]:
        sidecar = safe_path(root, path.relative_to(root).as_posix() + ".sha256")
        if checksum or not sidecar.exists():
            result["checksum"] = digest_file(path)
        else:
            result["checksum"] = sidecar.read_text().strip()
    return result


def segment_paths(root: Path) -> list[Path]:
    return [safe_path(root, p.relative_to(root)) for p in sorted((root / "streams").glob("*/*"))
            if p.suffix in ('.sqlite', '.parquet')]


@contextmanager
def segment_connection(path: Path):
    """SQLite for live/legacy data, or a small metadata-only Parquet connection."""
    if path.suffix == '.parquet':
        from .columnar import open_parquet_metadata
        with closing(open_parquet_metadata(path)) as db:
            yield db
    else:
        with connect_read(path) as db:
            yield db


def resolve_native_payload(root: Path, record: dict, *, files=None) -> dict:
    """Read a verified byte slice of an archive-local retained original."""
    if record.get('native_payload') is None and record.get('source_byte_offset') is not None:
        provenance = record['source_provenance']
        provenance = json.loads(provenance) if isinstance(provenance, str) else provenance
        relative = provenance['retained_path']
        offset, size = record['source_byte_offset'], record['source_byte_length']
        if offset < 0 or size < 0:
            raise ValueError('Invalid native source byte range')
        if files is None:
            with safe_path(root, relative).open('rb') as source:
                source.seek(offset)
                payload = source.read(size)
        else:
            if relative not in files:
                if len(files) >= 8:
                    _, oldest = files.popitem(last=False)
                    oldest.close()
                files[relative] = safe_path(root, relative).open('rb')
            source = files.pop(relative)
            files[relative] = source
            source.seek(offset)
            payload = source.read(size)
        if len(payload) != size:
            raise ValueError('Native source byte range exceeds retained file')
        record['native_payload'] = payload
    record.pop('source_byte_offset', None)
    record.pop('source_byte_length', None)
    return record


@contextmanager
def native_payload_reader(root: Path):
    """A bounded, operation-local cache for archive-local original files."""
    files = OrderedDict()
    try:
        yield lambda record: resolve_native_payload(root, record, files=files)
    finally:
        for source in files.values():
            source.close()


def iter_segment_records(root: Path, path: Path):
    """Stream legacy-shaped logical records in original record-ID order."""
    from . import compact
    with native_payload_reader(root) as resolve:
        if path.suffix == '.parquet':
            from .columnar import iter_physical_rows
            with segment_connection(path) as db:
                for physical in iter_physical_rows(path):
                    yield resolve(compact.decode_record(db, physical))
        else:
            with connect_read(path) as db:
                iterator = (compact.decode_record(db, row) for row in db.execute('SELECT * FROM records ORDER BY record_id')) if compact.is_compact(db) else db.execute('SELECT * FROM records ORDER BY record_id')
                for row in iterator:
                    yield resolve(dict(row))


def iter_segment_samples(root: Path, path: Path):
    """Stream encoded logical samples, including exact individual QC outcomes."""
    from . import compact
    if path.suffix == '.parquet':
        from .columnar import iter_physical_rows
        with segment_connection(path) as db:
            for physical in iter_physical_rows(path):
                yield from sorted(compact.decode_samples(db, physical), key=lambda sample: sample['sample_id'])
    else:
        with connect_read(path) as db:
            if compact.is_compact(db):
                for physical in db.execute('SELECT * FROM records ORDER BY record_id'):
                    yield from sorted(compact.decode_samples(db, physical), key=lambda sample: sample['sample_id'])
            else:
                import itertools
                groups = itertools.groupby(db.execute('SELECT * FROM qc_results ORDER BY sample_id'), lambda q: q['sample_id'])
                qc_id, group = next(groups, (None, ()))
                for item in db.execute('''SELECT s.*,r.receive_time_ns,r.acquisition_number,r.acquisition_time_ns
                        FROM samples s JOIN records r USING(record_id) ORDER BY s.sample_id'''):
                    row = dict(item)
                    while qc_id is not None and qc_id < row['sample_id']:
                        qc_id, group = next(groups, (None, ()))
                    row['qc_results'] = {q['test_identifier']: {'flag': q['flag'], 'reason': q['reason']}
                                         for q in group} if qc_id == row['sample_id'] else {}
                    if qc_id == row['sample_id']:
                        qc_id, group = next(groups, (None, ()))
                    yield row


def update_catalog(root: Path, path: Path, *, info: dict | None = None) -> None:
    """Publish committed segment statistics, scanning only when not supplied.

    The writer maintains counts and time bounds while appending. Readers and
    catalog recovery can always reconstruct the same statistics from segments.
    """
    if info is None:
        info = segment_info(root, path)
    catalog_path = safe_path(root, "catalog.sqlite")
    with closing(sqlite3.connect(catalog_path)) as db, db:
        db.executescript(CATALOG_SCHEMA)
        columns = list(info)
        db.execute(f"INSERT OR REPLACE INTO segments ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", list(info.values()))


def rebuild_index(root: str | Path) -> int:
    root = Path(root).resolve()
    # Build elsewhere and replace so readers never see a partially populated index.
    temp = safe_path(root, "catalog.rebuilding.sqlite")
    temp.unlink(missing_ok=True)
    with closing(sqlite3.connect(temp)) as db, db:
        db.executescript(CATALOG_SCHEMA)
        for path in segment_paths(root):
            info = segment_info(root, path)
            columns = list(info)
            db.execute(f"INSERT INTO segments ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", list(info.values()))
    temp.replace(safe_path(root, "catalog.sqlite"))
    return len(segment_paths(root))


def segment_candidates(root: Path, stream: str | None, start: int | None, end: int | None, time_basis: str) -> list[dict]:
    if time_basis not in ("event", "receive"):
        raise ValueError("time_basis must be 'event' or 'receive'")
    catalog = safe_path(root, "catalog.sqlite")
    if catalog.exists():
        with connect_read(catalog) as db:
            where, args = [], []
            if stream is not None:
                where.append("stream_key=?")
                args.append(stream)
            if start is not None:
                where.append(f"max_{time_basis}_time_ns>=?")
                args.append(start)
            if end is not None:
                where.append(f"min_{time_basis}_time_ns<?")
                args.append(end)
            rows = [dict(r) for r in db.execute("SELECT * FROM segments" + (" WHERE " + " AND ".join(where) if where else ""), args)]
            known = {r["path"]: dict(r) for r in db.execute("SELECT path,stream_key,sealed FROM segments")}
        # A crash can commit a segment transaction before catalog refresh. Always
        # include active/new segments; immutable segment bounds may use the index.
        indexed = {r["path"] for r in rows}
        for path in segment_paths(root):
            relative = path.relative_to(root).as_posix()
            entry = known.get(relative)
            # Published sealed bounds are immutable. Open only active or newly
            # discovered databases instead of reopening every sealed segment
            # for every scalar interpolation lookup.
            if entry is None or (not entry["sealed"] and relative not in indexed and (stream is None or entry["stream_key"] == stream)):
                info = segment_info(root, path)
                if stream is None or info["stream_key"] == stream:
                    rows.append(info)
        return rows
    return [info for p in segment_paths(root) if (info := segment_info(root, p)) and (stream is None or info["stream_key"] == stream)]


def _compact_rows(root, path, db, *, samples, channel, start, end, time_basis, count, reverse):
    """Read compact event columns and reconstruct the existing logical API."""
    from . import compact
    field = time_basis + '_time_ns'
    columns = None
    prefix = None
    if samples:
        definition = db.execute('SELECT channel_id FROM compact_channels WHERE channel_key=?', (channel,)).fetchone()
        if definition is None:
            return []
        prefix = f"c{definition[0]}_"
    if path.suffix == '.parquet':
        from .columnar import query_physical_rows, parquet_metadata
        if samples:
            columns = [c['name'] for c in parquet_metadata(path)['record_columns']
                       if c['name'].startswith(prefix) or c['name'] in (
                           'record_id', 'event_time_ns', 'receive_time_ns', 'acquisition_number', 'acquisition_time_ns')]
        physical = query_physical_rows(path, start=start, end=end, time_basis=time_basis, columns=columns,
                                       count=count, reverse=reverse, required_column=prefix + 'sample_id' if prefix else None)
    else:
        where, args = [], []
        if prefix:
            where.append(prefix + 'sample_id IS NOT NULL')
        for operator, value in (('>=', start), ('<', end)):
            if value is not None:
                where.append(field + operator + '?')
                args.append(value)
        direction = 'DESC' if reverse else 'ASC'
        projection = ','.join(['record_id', 'event_time_ns', 'receive_time_ns',
            'acquisition_number', 'acquisition_time_ns'] + [prefix + name for name in (
                'sample_id', 'native', 'value', 'changed', 'profile', 'details')]) if prefix else '*'
        query = 'SELECT ' + projection + ' FROM records' + (' WHERE ' + ' AND '.join(where) if where else '')
        query += f' ORDER BY {field} {direction},acquisition_number {direction} LIMIT ?'
        args.append(count)
        physical = db.execute(query, args)

    def decoded():
        with native_payload_reader(root) as resolve:
            for item in physical:
                if samples:
                    yield from compact.decode_samples(db, item, [channel])
                else:
                    yield resolve(compact.decode_record(db, item))

    key = lambda row: (row[field] is not None, row[field] if row[field] is not None else -(2**63),
                       row['acquisition_time_ns'], row['acquisition_number'])
    return (heapq.nlargest if reverse else heapq.nsmallest)(count, decoded(), key=key)


def _observation_row(db, row, definition, annotations):
    row["value"] = decode_value(row)
    row["native_value"] = decode_value(row, "native")
    row["units"] = definition.units
    row["native_units"] = definition.calibration.input_units if definition.calibration else definition.units
    row["standard_name"] = definition.standard_name
    row["native_standard_name"] = None if definition.calibration else definition.standard_name
    row["physical"] = definition.physical
    row["calibration_id"] = definition.calibration.id if definition.calibration else None
    if 'qc_results' not in row:
        row["qc_results"] = {q["test_identifier"]: {"flag": q["flag"], "reason": q["reason"]} for q in db.execute("SELECT * FROM qc_results WHERE sample_id=?", (row["sample_id"],))}
    for column in ("value_integer", "value_real", "value_text", "value_blob", "native_integer", "native_real", "native_text", "native_blob"):
        row.pop(column)
    return annotations.apply(row, row["channel_key"])


class ObservationReader:
    """Operation-local metadata and read connections; never shared across jobs.

    A reader captures current policies and segment identities once. Explorer
    checks the archive fingerprint before publishing results, so a concurrent
    writer cannot silently produce a mixed analysis product.
    """
    def __init__(self, root, *, manual_flags=None):
        from .config import load_config
        from .manual_flags import load_manual_flags
        self.root = Path(root).resolve()
        # A retrieval operation has one reviewed annotation snapshot. Reusing
        # it prevents edits in another window from mixing policies mid-query.
        self.manual_flags = manual_flags if manual_flags is not None else load_manual_flags(self.root)
        self.config = load_config(safe_path(self.root, "instruments.toml"))
        self.configurations = [self.config] + [load_revision(self.root, path.stem)
            for path in safe_path(self.root, "revisions").glob("*.toml")]
        self.infos = segment_candidates(self.root, None, None, None, "event")
        self.connections = OrderedDict()
        self.channel_streams = {}
        self.segments_by_uuid = {info["segment_uuid"]: info for info in self.infos}
        self.record_layouts = {}
        self.parquet_records = None

    def candidates(self, stream, start, end, time_basis):
        return [info for info in self.infos if (stream is None or info["stream_key"] == stream)
                and (not info["sealed"] or (
                    (start is None or info[f"max_{time_basis}_time_ns"] is not None and info[f"max_{time_basis}_time_ns"] >= start)
                    and (end is None or info[f"min_{time_basis}_time_ns"] is not None and info[f"min_{time_basis}_time_ns"] < end)))]

    @contextmanager
    def connection(self, path):
        # SQLite and Parquet metadata connections are both bounded and owned by
        # segment_connection; its cleanup also releases compact layout caches.
        if path not in self.connections:
            manager = segment_connection(path)
            self.connections[path] = (manager, manager.__enter__())
            if len(self.connections) > 24:
                _, (expired, _) = self.connections.popitem(last=False)
                expired.__exit__(None, None, None)
        else:
            self.connections.move_to_end(path)
        yield self.connections[path][1]

    def read(self, channel, **options):
        return _read(self.root, samples=True, channel=channel, reader=self, **options)

    def neighbors(self, channel, timestamp):
        return neighbors(self.root, channel, timestamp, reader=self)

    def record_inputs(self, anchor_row, channel_keys):
        """Read siblings by acquisition identity, including their original sample flags.

        Missing channel samples are absent from the mapping. Event timestamps
        may repeat within and across segments and never participate in this join.
        """
        from . import compact
        keys = tuple(dict.fromkeys(channel_keys))
        if not keys:
            return {}
        info = self.segments_by_uuid[anchor_row["segment_uuid"]]
        record_id = anchor_row["record_id"]
        uuid = info["segment_uuid"]
        if uuid not in self.record_layouts:
            path = safe_path(self.root, info["path"])
            definitions = load_revision(self.root, info["config_digest"]).channels()
            with self.connection(path) as db:
                prefixes = ({key: f"c{num}_" for num, key in db.execute(
                    "SELECT channel_id,channel_key FROM compact_channels")}
                    if compact.is_compact(db) else None)
            self.record_layouts[uuid] = path, definitions, prefixes
        path, definitions, prefixes = self.record_layouts[uuid]
        with self.connection(path) as db:
            if prefixes is None:
                placeholders = ",".join("?" for _ in keys)
                rows = db.execute(
                    "SELECT s.*,r.receive_time_ns,r.acquisition_number,r.acquisition_time_ns "
                    "FROM samples s JOIN records r USING(record_id) "
                    f"WHERE s.record_id=? AND s.channel_key IN ({placeholders})", (record_id, *keys))
            else:
                fields = ["record_id", "event_time_ns", "receive_time_ns",
                          "acquisition_number", "acquisition_time_ns"]
                fields.extend(prefixes[key] + suffix for key in keys if key in prefixes
                              for suffix in ("sample_id", "native", "value", "changed", "profile", "details"))
                if path.suffix == ".parquet":
                    from .columnar import ParquetRecordReader
                    if self.parquet_records is None or self.parquet_records.path != path:
                        if self.parquet_records is not None:
                            self.parquet_records.close()
                        self.parquet_records = ParquetRecordReader(path)
                    item = self.parquet_records.get(record_id, fields)
                else:
                    item = db.execute("SELECT " + ",".join(fields) +
                                      " FROM records WHERE record_id=?", (record_id,)).fetchone()
                rows = compact.decode_samples(db, item, keys) if item is not None else ()
            result = {}
            for item in rows:
                row = dict(item)
                key = row["channel_key"]
                row.update(segment_uuid=uuid, stream_key=info["stream_key"], config_digest=info["config_digest"])
                result[key] = _observation_row(db, row, definitions[key], self.manual_flags)
            return result

    def close(self):
        if self.parquet_records is not None:
            self.parquet_records.close()
            self.parquet_records = None
        while self.connections:
            _, (manager, _) = self.connections.popitem()
            manager.__exit__(None, None, None)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _read(root: Path, *, samples: bool, stream: str | None = None, channel: str | None = None, start: int | None = None, end: int | None = None, time_basis: str = "event", limit: int = 1000, offset: int = 0, reverse: bool = False, reader: ObservationReader | None = None) -> list[dict]:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS}; offset must be nonnegative")
    if start is not None and end is not None and end <= start:
        raise ValueError("end must be after start")
    root = Path(root).resolve()
    annotations = None
    if samples:
        from .manual_flags import load_manual_flags
        annotations = reader.manual_flags if reader is not None else load_manual_flags(root)
    from .config import load_config
    config = reader.config if reader else load_config(safe_path(root, "instruments.toml"))
    channel_streams = None
    if channel is not None:
        configurations = reader.configurations if reader else [config] + [load_revision(root, p.stem) for p in safe_path(root, "revisions").glob("*.toml")]
        if reader and channel in reader.channel_streams:
            channel_streams = reader.channel_streams[channel]
        else:
            channel_streams = {s.key for c in configurations for s in c.streams().values() if any(ch.key == channel for ch in s.channels)}
            if reader:
                reader.channel_streams[channel] = channel_streams
        if not channel_streams:
            raise KeyError(f"Unknown channel: {channel}")
        if len(channel_streams) == 1:
            stream = next(iter(channel_streams))
    rows = []
    # Event-time sample queries must constrain the indexed sample timestamp,
    # rather than join every channel row before filtering its source record.
    field = "s.event_time_ns" if samples and time_basis == "event" else f"r.{time_basis}_time_ns"
    candidates = reader.candidates(stream, start, end, time_basis) if reader else segment_candidates(root, stream, start, end, time_basis)
    bound_field = ('max_' if reverse else 'min_') + time_basis + '_time_ns'
    bounded = start is not None or end is not None
    if bounded:
        candidates.sort(key=lambda info: (info[bound_field] is not None, info[bound_field] or -(2**63)), reverse=reverse)
    best_time = None
    for info in candidates:
        if channel_streams is not None and info["stream_key"] not in channel_streams:
            continue
        bound = info[bound_field]
        if bounded and best_time is not None and bound is not None:
            if (reverse and bound < best_time) or (not reverse and bound > best_time):
                continue
        path = safe_path(root, info["path"])
        where, args = [], []
        if samples:
            where.append("s.channel_key=?")
            args.append(channel)
        if start is not None:
            where.append(f"{field}>=?")
            args.append(start)
        if end is not None:
            where.append(f"{field}<?")
            args.append(end)
        query = ("SELECT s.*,r.receive_time_ns,r.acquisition_number,r.acquisition_time_ns "
                 "FROM samples s JOIN records r USING(record_id)" if samples else "SELECT r.* FROM records r")
        query += (" WHERE " + " AND ".join(where)) if where else ""
        direction = "DESC" if reverse else "ASC"
        query += f" ORDER BY {field} {direction},r.acquisition_number {direction} LIMIT ?"
        args.append(limit + offset)
        with (reader.connection(path) if reader else segment_connection(path)) as db:
            from .compact import is_compact
            revision = load_revision(root, info["config_digest"])
            definition = revision.channels()[channel] if samples else None
            items = _compact_rows(root, path, db, samples=samples, channel=channel, start=start, end=end,
                                  time_basis=time_basis, count=limit + offset, reverse=reverse) if is_compact(db) else db.execute(query, args)
            for item in items:
                row = dict(item)
                row.update(segment_uuid=info["segment_uuid"], stream_key=info["stream_key"], config_digest=info["config_digest"])
                if samples:
                    row = _observation_row(db, row, definition, annotations)
                else:
                    for key in ("source_timestamp", "source_provenance", "diagnostics"):
                        row[key] = json.loads(row[key]) if row[key] is not None else None
                rows.append(row)
                timestamp = row[time_basis + '_time_ns']
            if bounded and len(rows) >= limit + offset:
                # Only prune a segment once the global result page is full;
                # equal timestamp bounds still participate in duplicate ties.
                times = sorted((row[time_basis + '_time_ns'] for row in rows
                                if row[time_basis + '_time_ns'] is not None), reverse=reverse)
                if len(times) >= limit + offset:
                    best_time = times[limit + offset - 1]
    # Null times are returned only in unbounded raw/observation queries.
    key = f"{time_basis}_time_ns"
    rows.sort(key=lambda r: (r[key] is not None, r[key] if r[key] is not None else -(2**63), r["acquisition_time_ns"], r["acquisition_number"], r["segment_uuid"]), reverse=reverse)
    return rows[offset:offset + limit]


def read_observations(root: Path, channel: str, start: int | None = None, end: int | None = None, time_basis: str = "event", limit: int = 1000, offset: int = 0, reverse: bool = False, *, _reader: ObservationReader | None = None) -> list[dict]:
    return _read(root, samples=True, channel=channel, start=start, end=end, time_basis=time_basis, limit=limit, offset=offset, reverse=reverse, reader=_reader)


def read_records(root: Path, stream: str | None = None, start: int | None = None, end: int | None = None, time_basis: str = "event", limit: int = 1000, offset: int = 0, reverse: bool = False) -> list[dict]:
    return _read(root, samples=False, stream=stream, start=start, end=end, time_basis=time_basis, limit=limit, offset=offset, reverse=reverse)


def neighbors(root: Path, channel: str, timestamp_ns: int, time_basis: str = "event", *, reader: ObservationReader | None = None) -> tuple[dict | None, dict | None]:
    if reader is None:
        with ObservationReader(root) as context:
            return neighbors(root, channel, timestamp_ns, time_basis, reader=context)
    read = reader.read
    upper = timestamp_ns + 1 if timestamp_ns < 2**63 - 1 else None
    before = read(channel, end=upper, time_basis=time_basis, limit=1, reverse=True)
    after = read(channel, start=upper, time_basis=time_basis, limit=1) if upper is not None else []
    key = f"{time_basis}_time_ns"
    if after:
        instant = after[0][key]
        after = read(channel, start=instant, end=instant + 1 if instant < 2**63 - 1 else None,
                                  time_basis=time_basis, limit=1, reverse=True)
    return (before[0] if before and before[0][key] is not None else None,
            after[0] if after and after[0][key] is not None else None)
