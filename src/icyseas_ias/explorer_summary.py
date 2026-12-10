"""Disposable, bounded multiresolution plot summaries; never scientific storage."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import base64
from hashlib import sha256
import json
import math
from pathlib import Path
from numbers import Real
import sqlite3
import threading
from time import monotonic
from typing import Callable

BLOCK_ROWS = 256
MAX_CACHE_BYTES = 256 * 1024 * 1024
MAX_CACHE_FILES = 32
CACHE_VERSION = 1
_BUILD_SLOTS = threading.BoundedSemaphore(2)
_LOCKS = {}
_LOCKS_LOCK = threading.Lock()


def _identity(row):
    return [row.get('segment_uuid'), row.get('sample_id'), row.get('record_id')]


def node(rows, anomaly):
    candidates = {}
    for row in rows:
        candidates.setdefault('first', row)
        candidates['last'] = row
        value = row.get('display_value', row.get('value'))
        if isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value):
            if 'min' not in candidates or value < candidates['min'].get('display_value', candidates['min'].get('value')):
                candidates['min'] = row
            if 'max' not in candidates or value > candidates['max'].get('display_value', candidates['max'].get('value')):
                candidates['max'] = row
        if anomaly(row):
            candidates.setdefault('anomaly', row)
        if row.get('data_gap'):
            candidates.setdefault('gap', row)
    selected = {row['_index']: row for row in candidates.values()}
    return {'count': len(rows), 'low': rows[0]['timestamp_ns'], 'high': rows[-1]['timestamp_ns'],
            'anomalies': dict(Counter(str(row.get('display_qc', row.get('qc'))) for row in rows if anomaly(row))),
            'rows': [selected[key] for key in sorted(selected)]}


def merge(left, right, anomaly):
    result = node(left['rows'] + right['rows'], anomaly)
    result.update(count=left['count'] + right['count'], low=left['low'], high=right['high'],
                  anomalies=dict(Counter(left['anomalies']) + Counter(right['anomalies'])))
    return result


class Reducer:
    """At most twice the output bucket count, independent of input size."""
    def __init__(self, budget, anomaly):
        self.budget = budget
        self.capacity = max(1, budget // 6)
        self.exact = []
        self.exact_possible = True
        self.anomaly = anomaly
        self.width = 1
        self.buckets = {}

    @property
    def nodes(self):
        return [self.buckets[key] for key in sorted(self.buckets)]

    def _insert(self, item):
        key = item['rows'][0]['_index'] // self.width
        previous = self.buckets.get(key)
        self.buckets[key] = merge(previous, item, self.anomaly) if previous is not None else item

    def add(self, item):
        if self.exact_possible:
            if item['count'] != len(item['rows']) or len(self.exact) + item['count'] > self.budget:
                self.exact_possible = False
                self.exact = []
            else:
                self.exact.extend(item['rows'])
        # Every bucket represents the same rank width. Mixing growing old
        # buckets with fresh singleton nodes repeatedly coarsens the beginning
        # of a deployment while spending nearly all detail on its final tail.
        # Cached summaries are atomic blocks, so widen to their rank span too.
        span = item['rows'][-1]['_index'] - item['rows'][0]['_index'] + 1
        while self.width < span:
            self._coarsen()
        self._insert(item)
        while len(self.buckets) > 2 * self.capacity:
            self._coarsen()

    def _coarsen(self):
        previous = self.nodes
        self.width *= 2
        self.buckets = {}
        for item in previous:
            self._insert(item)

    def result(self):
        while len(self.nodes) > self.capacity:
            self._coarsen()
        all_rows = ({row['_index']: row for row in self.exact} if self.exact_possible else
                    {row['_index']: row for item in self.nodes for row in item['rows']})
        chosen = [dict(all_rows[key]) for key in sorted(all_rows)]
        total = sum(item['count'] for item in self.nodes)
        anomalies = sum((Counter(item['anomalies']) for item in self.nodes), Counter())
        retained = Counter(str(row.get('display_qc', row.get('qc'))) for row in chosen if self.anomaly(row))
        previous = None
        for row in chosen:
            row['break_before'] = previous is None or row['_run'] != previous['_run']
            previous = row
        for row in chosen:
            row.pop('_index', None)
            row.pop('_run', None)
        return {'rows': chosen, 'total_points': total, 'returned_points': len(chosen),
                'downsampled': total > len(chosen), 'omitted_anomalies': sum((anomalies - retained).values()),
                'anomaly_counts': dict(anomalies), 'omitted_anomaly_counts': dict(anomalies - retained),
                'start_ns': min((item['low'] for item in self.nodes), default=None),
                'end_ns': max((item['high'] for item in self.nodes), default=-1) + 1 if self.nodes else None}


def _cache_json_default(value):
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    raise TypeError(f'Unsupported cached value: {type(value).__name__}')


def _save_node(db, level, index, item):
    db.execute('INSERT INTO blocks VALUES (?,?,?,?,?)',
               (level, index, item['low'], item['high'], json.dumps(item, separators=(',', ':'), default=_cache_json_default)))


def _trim(root, current):
    files = sorted(root.glob('*.sqlite'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    size = 0
    for i, path in enumerate(files):
        size += path.stat().st_size
        if (i >= MAX_CACHE_FILES or size > MAX_CACHE_BYTES) and path != current:
            try:
                path.unlink()
            except OSError:
                pass


def summarize(*, cache_root: Path, cache_key: str, fingerprint: str, left, right,
              native: bool, make_rows: Callable, annotated: Callable, anomaly: Callable,
              budget: int, cancelled: Callable, progress: Callable | None = None):
    """Reuse complete summary blocks, rereading only partial boundary blocks.

    Cache bounds describe the exact original query. Native contained selections
    can reuse its hierarchy; evaluated grids use an exact query-specific key.
    Cache failures always fall back to an authoritative one-pass read.
    """
    try:
        cache_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        reducer = Reducer(budget, anomaly)
        count = 0
        last_progress = monotonic()
        for row in annotated(make_rows(left, right)):
            cancelled()
            reducer.add(node([row], anomaly))
            count += 1
            if progress and (count == 1 or monotonic() - last_progress >= .25):
                progress(count)
                last_progress = monotonic()
        cancelled()
        return {**reducer.result(), 'cache_hit': False}
    key = sha256(cache_key.encode()).hexdigest()
    path = cache_root / (key + '.sqlite')
    with _LOCKS_LOCK:
        entry = _LOCKS.setdefault(str(path), [threading.Lock(), 0])
        entry[1] += 1
        lock = entry[0]
    acquired = False
    try:
        while not lock.acquire(timeout=.05):
            cancelled()
        acquired = True
        cancelled()
        try:
            with closing(sqlite3.connect(path)) as db:
                metadata = json.loads(db.execute('SELECT payload FROM metadata').fetchone()[0])
                covers = ((metadata['left'] is None or left is not None and metadata['left'] <= left)
                          and (metadata['right'] is None or right is not None and right <= metadata['right']))
                if metadata.get('cache_version') == CACHE_VERSION and metadata['fingerprint'] == fingerprint and covers:
                    result = _read(db, left, right, make_rows, annotated, anomaly, budget, cancelled, progress)
                    path.touch()
                    return {**result, 'cache_hit': True}
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
            pass
        # Each build is atomic: interrupted/cancelled work never becomes reusable.
        pending = path.with_name(path.name + '.pending')
        reducer = Reducer(budget, anomaly)
        while not _BUILD_SLOTS.acquire(timeout=.05):
            cancelled()
        try:
            pending.unlink(missing_ok=True)
            with closing(sqlite3.connect(pending)) as db, db:
                db.execute('PRAGMA max_page_count=65536')
                db.execute('CREATE TABLE metadata(payload TEXT NOT NULL)')
                db.execute('CREATE TABLE blocks(level INTEGER, ordinal INTEGER, low INTEGER, high INTEGER, payload TEXT, PRIMARY KEY(level,ordinal))')
                block, count, index = [], 0, 0
                last_progress = monotonic()
                for row in annotated(make_rows(left, right)):
                    cancelled()
                    block.append(row)
                    reducer.add(node([row], anomaly))
                    count += 1
                    if len(block) == BLOCK_ROWS:
                        item = node(block, anomaly)
                        _save_node(db, 0, index, item)
                        index += 1
                        block = []
                    if progress and (count == 1 or monotonic() - last_progress >= .25):
                        progress(count)
                        last_progress = monotonic()
                if block:
                    item = node(block, anomaly)
                    _save_node(db, 0, index, item)
                    index += 1
                level, length = 0, index
                while length > 1:
                    cancelled()
                    previous = None
                    target = 0
                    for (payload,) in db.execute('SELECT payload FROM blocks WHERE level=? ORDER BY ordinal', (level,)):
                        item = json.loads(payload)
                        if previous is None:
                            previous = item
                        else:
                            _save_node(db, level + 1, target, merge(previous, item, anomaly))
                            target += 1
                            previous = None
                    if previous is not None:
                        _save_node(db, level + 1, target, previous)
                        target += 1
                    level, length = level + 1, target
                db.execute('INSERT INTO metadata VALUES (?)', (json.dumps({'fingerprint': fingerprint, 'cache_version': CACHE_VERSION,
                    'left': left, 'right': right, 'levels': level, 'count': count}),))
            cancelled()
            pending.replace(path)
            _trim(cache_root, path)
        except (sqlite3.Error, OSError, TypeError):
            # Cache is optional. If writing failed partway, obtain a clean
            # authoritative result rather than returning an incomplete count.
            reducer = Reducer(budget, anomaly)
            for row in annotated(make_rows(left, right)):
                cancelled()
                reducer.add(node([row], anomaly))
        finally:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass
            _BUILD_SLOTS.release()
        if progress:
            progress(sum(item['count'] for item in reducer.nodes))
        return {**reducer.result(), 'cache_hit': False}
    finally:
        if acquired:
            lock.release()
        with _LOCKS_LOCK:
            entry[1] -= 1
            for name in list(_LOCKS):
                if len(_LOCKS) <= 32:
                    break
                if _LOCKS[name][1] == 0:
                    del _LOCKS[name]


def _read(db, left, right, make_rows, annotated, anomaly, budget, cancelled, progress):
    metadata = json.loads(db.execute('SELECT payload FROM metadata').fetchone()[0])
    reducer = Reducer(budget, anomaly)
    desired = max(0, metadata['levels'] - max(0, (max(1, budget // 6)).bit_length() - 1))
    processed = 0

    def visit(level, index):
        nonlocal processed
        cancelled()
        found = db.execute('SELECT low,high,payload FROM blocks WHERE level=? AND ordinal=?', (level, index)).fetchone()
        if found is None:
            return
        low, high, payload = found
        if left is not None and high < left or right is not None and low >= right:
            return
        complete = (left is None or low >= left) and (right is None or high < right)
        item = json.loads(payload)
        if complete and level <= desired:
            reducer.add(item)
            processed += item['count']
        elif level:
            visit(level - 1, index * 2)
            visit(level - 1, index * 2 + 1)
        else:
            # Partial blocks are decoded from original observations. Stable
            # identities distinguish duplicate timestamps at block boundaries.
            started = False
            offset = 0
            first_run = 0
            first, last = _identity(item['rows'][0]), _identity(item['rows'][-1])
            original_rows = []
            for row in annotated(make_rows(low, high + 1)):
                cancelled()
                identity = _identity(row)
                if identity == first:
                    started = True
                    first_run = row['_run']
                if started and (left is None or row['timestamp_ns'] >= left) and (right is None or row['timestamp_ns'] < right):
                    # Rank is only an ordering key inside this projection.
                    row['_index'] = item['rows'][0]['_index'] + offset
                    row['_run'] = item['rows'][0]['_run'] + row['_run'] - first_run
                    original_rows.append(row)
                if started and identity == last:
                    break
                if started:
                    offset += 1
            if original_rows:
                reducer.add(node(original_rows, anomaly))
                processed += len(original_rows)
        if progress:
            progress(processed)

    if metadata['count']:
        visit(metadata['levels'], 0)
    result = reducer.result()
    if result['total_points'] <= budget and result['downsampled']:
        reducer = Reducer(budget, anomaly)
        for row in annotated(make_rows(left, right)):
            cancelled()
            reducer.add(node([row], anomaly))
        result = reducer.result()
    return result
