"""Standard Parquet sealing for compact event rows, with bounded memory.

Instrument configuration remains in immutable TOML revisions. The Parquet
footer holds the compact segment's small dictionaries and SQLite declarations,
so decoding has the same implementation as live SQLite. Native bytes are BINARY.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import heapq
import itertools
import json
import os
from pathlib import Path
import sqlite3
import time

from . import defaults


def row_group_policy(*, row_group_seconds=None, row_group_size=None) -> dict:
    """Resolve and validate time-based defaults or an explicit row-count override."""
    if row_group_size is not None:
        if row_group_seconds is not None:
            raise ValueError('Choose row_group_seconds or row_group_size, not both')
        if isinstance(row_group_size, bool) or not isinstance(row_group_size, int) or row_group_size < 1:
            raise ValueError('row_group_size must be a positive integer')
        return {'mode': 'rows', 'rows': row_group_size}
    from .interpolation import seconds_ns
    seconds = defaults.ROW_GROUP_SECONDS if row_group_seconds is None else row_group_seconds
    if isinstance(seconds, bool):
        raise ValueError('row_group_seconds must be positive and finite')
    duration = seconds_ns(seconds)
    if duration <= 0:
        raise ValueError('row_group_seconds must be positive and finite')
    return {'mode': 'event_time', 'seconds': float(seconds), 'duration_ns': duration,
            'max_rows': defaults.MAX_TIME_GROUP_ROWS, 'untimed_max_rows': defaults.UNTIMED_GROUP_ROWS}


def _event_groups(cursor, policy):
    """Keep acquisition order, flushing at time-bucket changes or row limits.

    Late events can produce multiple groups for the same time bucket. Unknown
    event times form separate, bounded groups and remain unknown in the data.
    Empty time buckets produce no rows or synthetic missing observations.
    """
    if policy['mode'] == 'rows':
        while rows := cursor.fetchmany(policy['rows']):
            yield rows
        return
    rows = []
    bucket = None
    for row in cursor:
        timestamp = row['event_time_ns']
        current = None if timestamp is None else timestamp // policy['duration_ns']
        cap = policy['untimed_max_rows'] if current is None else policy['max_rows']
        if rows and (current != bucket or len(rows) >= cap):
            yield rows
            rows = []
        bucket = current
        rows.append(row)
    if rows:
        yield rows


def _arrow():
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise ValueError("Parquet support requires pip install icyseas-ias[parquet]") from exc
    return pa, pq


def _digest(rows):
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        # Tuples preserve float64 bits as Python's exact round-trip repr, bytes,
        # nulls, and integer types. SQLite and Arrow return the same scalar types.
        digest.update(repr(tuple(row)).encode('utf-8'))
        count += 1
    return count, digest.hexdigest()


def seal_parquet(source_sqlite: Path, destination: Path, *, row_group_size: int | None = None,
                 row_group_seconds: float | None = None,
                 compression_level: int = defaults.COMPRESSION_LEVEL) -> dict:
    """Verify every physical cell before atomically publishing a sealed file.

    Never removes the source. Callers may remove a redundant representation
    only after this function succeeds and their catalog transaction commits.
    """
    from . import storage
    from .compact import is_compact
    policy = row_group_policy(row_group_seconds=row_group_seconds, row_group_size=row_group_size)
    pa, pq = _arrow()
    source_sqlite, destination = Path(source_sqlite), Path(destination)
    if destination.exists():
        raise ValueError(f'Destination exists: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.pending')
    if temporary.exists():
        raise ValueError(f'Incomplete seal exists: {temporary}; inspect before retrying')
    began = time.perf_counter()
    expected = hashlib.sha256()
    count = 0
    try:
        with storage.connect_read(source_sqlite) as db:
            if not is_compact(db):
                raise ValueError('Parquet sealing requires compact SQLite')
            if db.execute('SELECT sealed FROM segment_meta').fetchone()[0] != 1:
                raise ValueError('Seal SQLite before exporting Parquet')
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('SQLite integrity check failed')
            tables = []
            for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                if name == 'records':
                    continue
                # Table names come from our own SQLite schema; quote defensively.
                quoted = '"' + name.replace('"', '""') + '"'
                tables.append({'name': name, 'sql': sql,
                               'rows': [list(row) for row in db.execute(f'SELECT * FROM {quoted}')]})
            declarations = [dict(row) for row in db.execute('PRAGMA table_info(records)')]
            fields = []
            for column in declarations:
                kind = column['type'].upper()
                arrow_type = {'INTEGER': pa.int64(), 'REAL': pa.float64(),
                              'TEXT': pa.string(), 'BLOB': pa.binary()}.get(kind)
                if arrow_type is None:
                    raise ValueError(f'Unsupported SQLite type for Parquet: {kind}')
                fields.append(pa.field(column['name'], arrow_type))
            metadata = {'format': 'tas.compact.parquet.v0.2', 'tables': tables,
                        'record_columns': declarations,
                        'row_group_policy': policy,
                        'timestamp_unit': 'ns',
                        'timestamp_semantics': 'Integer source-normalized times; clock/basis in record metadata; no timezone inference'}
            from .compact import segment_stats
            metadata['statistics'] = segment_stats(db)
            metadata['acquisition'] = list(db.execute('SELECT MAX(acquisition_number),MAX(acquisition_time_ns) FROM records').fetchone())
            schema = pa.schema(fields, metadata={b'tas.metadata': json.dumps(metadata, allow_nan=False).encode()})
            cursor = db.execute('SELECT * FROM records ORDER BY record_id')
            with pq.ParquetWriter(temporary, schema, compression='zstd', compression_level=compression_level,
                                  write_statistics=True, version='2.6') as writer:
                for rows in _event_groups(cursor, policy):
                    for row in rows:
                        expected.update(repr(tuple(row)).encode())
                    count += len(rows)
                    table = pa.Table.from_arrays(
                        [pa.array([row[i] for row in rows], type=field.type) for i, field in enumerate(schema)],
                        schema=schema)
                    writer.write_table(table, row_group_size=len(rows))
        encoded_seconds = time.perf_counter() - began
        names = [column['name'] for column in declarations]
        actual = _digest(tuple(row[name] for name in names) for row in iter_physical_rows(temporary))
        if actual != (count, expected.hexdigest()):
            raise ValueError('Parquet cell-by-cell round-trip verification failed')
        # Windows requires a writable handle to flush the file to disk.
        with temporary.open('r+b') as file:
            os.fsync(file.fileno())
        os.replace(temporary, destination)
        with destination.with_suffix(destination.suffix + '.sha256').open('x') as file:
            file.write(storage.digest_file(destination) + '\n')
            file.flush()
            os.fsync(file.fileno())
        return {'records': count, 'bytes': destination.stat().st_size,
                'row_group_size': row_group_size, 'row_group_policy': policy,
                'row_group_seconds': policy.get('seconds'), 'compression_level': compression_level,
                'encode_seconds': encoded_seconds,
                'verify_seconds': time.perf_counter() - began - encoded_seconds,
                'seconds': time.perf_counter() - began, 'physical_sha256': expected.hexdigest()}
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def parquet_metadata(path: Path) -> dict:
    _, pq = _arrow()
    footer = pq.read_metadata(path)
    raw = (footer.metadata or {}).get(b'tas.metadata')
    if raw is None:
        raise ValueError('Missing IAS Parquet metadata')
    data = json.loads(raw)
    if data.get('format') != 'tas.compact.parquet.v0.2':
        raise ValueError('Unsupported IAS Parquet format')
    return data


def open_parquet_metadata(path: Path) -> sqlite3.Connection:
    """Recreate only small metadata tables, never scientific records, in memory."""
    from .compact import create_metadata_connection
    return create_metadata_connection(parquet_metadata(path))


def iter_physical_rows(path: Path, *, start: int | None = None, end: int | None = None,
                       time_basis: str = 'event', columns: list[str] | None = None,
                       reverse: bool = False):
    """Prune row groups using integer time statistics, then apply exact bounds.

    Acquisition order is retained on disk. Groups may contain out-of-order or
    duplicate event times; statistics are bounds, never a sorting assumption.
    """
    _, pq = _arrow()
    if time_basis not in ('event', 'receive'):
        raise ValueError('time_basis must be event or receive')
    field = time_basis + '_time_ns'
    parquet = pq.ParquetFile(path)
    names = parquet.schema_arrow.names
    field_index = names.index(field)
    selected = None if columns is None else list(dict.fromkeys([*columns, field]))
    indexes = range(parquet.num_row_groups - 1, -1, -1) if reverse else range(parquet.num_row_groups)
    for index in indexes:
        column = parquet.metadata.row_group(index).column(field_index)
        stats = column.statistics
        if start is not None or end is not None:
            if stats is not None and stats.null_count == parquet.metadata.row_group(index).num_rows:
                continue
            if stats is not None and stats.has_min_max:
                if start is not None and stats.max < start:
                    continue
                if end is not None and stats.min >= end:
                    continue
        table = parquet.read_row_group(index, columns=selected, use_threads=False)
        rows = table.to_pylist()
        if reverse:
            rows.reverse()
        for row in rows:
            timestamp = row[field]
            if start is not None and (timestamp is None or timestamp < start):
                continue
            if end is not None and (timestamp is None or timestamp >= end):
                continue
            yield row


def query_physical_rows(path: Path, *, start=None, end=None, time_basis='event',
                        columns=None, count=1000, reverse=False, required_column=None):
    """Use row-group bounds to stop bounded queries without assuming time order."""
    _, pq = _arrow()
    parquet = pq.ParquetFile(path)
    field = time_basis + '_time_ns'
    field_index = parquet.schema_arrow.names.index(field)
    selected = None if columns is None else list(dict.fromkeys([*columns, field]))
    groups = []
    for i in range(parquet.num_row_groups):
        group = parquet.metadata.row_group(i)
        stats = group.column(field_index).statistics
        if stats is not None and stats.has_min_max:
            if start is not None and stats.max < start or end is not None and stats.min >= end:
                continue
            bound = stats.max if reverse else (None if stats.null_count and start is None else stats.min)
        else:
            if (start is not None or end is not None) and stats is not None and stats.null_count == group.num_rows:
                continue
            bound = None
        groups.append((bound, i))
    def time_key(value):
        return value is not None, value if value is not None else -(2**63)
    groups.sort(key=lambda item: time_key(item[0]), reverse=reverse)
    best = []
    def key(row):
        return (*time_key(row[field]), row['acquisition_time_ns'], row['acquisition_number'])
    take = heapq.nlargest if reverse else heapq.nsmallest
    for bound, i in groups:
        if len(best) >= count and bound is not None:
            worst = best[-1][field]
            if worst is not None and ((reverse and bound < worst) or (not reverse and bound > worst)):
                continue
        table = parquet.read_row_group(i, columns=selected, use_threads=False)
        matches = []
        for row in table.to_pylist():
            timestamp = row[field]
            if start is not None and (timestamp is None or timestamp < start):
                continue
            if end is not None and (timestamp is None or timestamp >= end):
                continue
            if required_column is not None and row[required_column] is None:
                continue
            matches.append(row)
        best = take(count, itertools.chain(best, matches), key=key)
    return best


class ParquetRecordReader:
    """Seek by record ID in segments sealed in ascending record order."""

    def __init__(self, path):
        _, pq = _arrow()
        self.path = path
        self.file = pq.ParquetFile(path)
        self.group_max = []
        self.group_key = None
        self.table = None
        column = self.file.schema_arrow.names.index("record_id")
        for i in range(self.file.num_row_groups):
            stats = self.file.metadata.row_group(i).column(column).statistics
            if stats is None or not stats.has_min_max:
                self.group_max = None
                break
            self.group_max.append(stats.max)

    def get(self, record_id, columns):
        from bisect import bisect_left
        if self.group_max is None:
            groups = range(self.file.num_row_groups)
        else:
            index = bisect_left(self.group_max, record_id)
            groups = (index,) if index < len(self.group_max) else ()
        for index in groups:
            key = index, tuple(columns)
            if self.group_key != key:
                self.table = self.file.read_row_group(index, columns=columns, use_threads=False)
                self.ids = self.table.column("record_id").to_pylist()
                self.group_key = key
            offset = bisect_left(self.ids, record_id)
            if offset < len(self.ids) and self.ids[offset] == record_id:
                return self.table.slice(offset, 1).to_pylist()[0]
        return None

    def close(self):
        self.file.close()
        self.table = None
