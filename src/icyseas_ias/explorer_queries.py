"""Scientific read-side adapter for Explorer; the IAS query service owns evaluation.

Plots have a per-channel hard point budget. CSV iterates the unsimplified query.
Nanoseconds cross the JSON boundary as decimal strings, including nested sources.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import math
import os
import sqlite3
import hmac
import secrets
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
import tempfile
from uuid import uuid4
from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Event, Lock
from time import monotonic
from typing import Any, Literal

import anyio

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import storage
from .archive import Archive
from .analysis import AnalysisProfile, ENGINE_VERSION, iter_analysis, profile_digest, validate_profile
from . import recipes
from .manual_flags import EMPTY_REVISION, MANUAL_FLAGS_VERSION, load_manual_flags, latest_revision
from .interpolation import seconds_ns
from .query import UnknownChannelError, QueryCancelledError
from .timeutil import MAX_NS, MIN_NS, now_ns, parse_ns

PAGE_SIZE = 1000
PAYLOAD_PREVIEW_BYTES = 16_384
JS_SAFE_INTEGER = 2**53 - 1
DISCONNECT_POLL_SECONDS = 0.05
QUERY_TOKEN_TTL_SECONDS = 60.0
QUERY_TOKEN_LIMIT = 1024


@dataclass
class _QueryTokenEntry:
    stopped: Event = field(default_factory=Event)
    active: bool = False
    expires: float = 0.0


_QUERY_TOKENS: OrderedDict[tuple[str, str], _QueryTokenEntry] = OrderedDict()
_QUERY_TOKENS_LOCK = Lock()


def _query_token_entry(key: tuple[str, str]) -> _QueryTokenEntry:
    """Called with the registry lock held; never evict an active query."""
    now = monotonic()
    for expired in [name for name, entry in _QUERY_TOKENS.items()
                    if not entry.active and entry.expires <= now]:
        del _QUERY_TOKENS[expired]
    if key not in _QUERY_TOKENS:
        while len(_QUERY_TOKENS) >= QUERY_TOKEN_LIMIT:
            expired = next((name for name, entry in _QUERY_TOKENS.items() if not entry.active), None)
            if expired is None:
                raise HTTPException(429, "Too many active cancellable queries")
            del _QUERY_TOKENS[expired]
        _QUERY_TOKENS[key] = _QueryTokenEntry(expires=now + QUERY_TOKEN_TTL_SECONDS)
    _QUERY_TOKENS.move_to_end(key)
    return _QUERY_TOKENS[key]


def _register_query_token(archive_id: str, query_id: str) -> Event:
    with _QUERY_TOKENS_LOCK:
        entry = _query_token_entry((archive_id, query_id))
        if entry.active:
            raise HTTPException(409, "Query ID is already active; use a new ID for each query")
        entry.active = True
        return entry.stopped


def _cancel_query_token(archive_id: str, query_id: str) -> None:
    with _QUERY_TOKENS_LOCK:
        entry = _query_token_entry((archive_id, query_id))
        # A short inactive tombstone also handles cancellation arriving before
        # the query POST reaches its worker through a proxy.
        entry.stopped.set()
        entry.expires = monotonic() + QUERY_TOKEN_TTL_SECONDS


def _finish_query_token(archive_id: str, query_id: str, stopped: Event) -> None:
    with _QUERY_TOKENS_LOCK:
        entry = _QUERY_TOKENS.get((archive_id, query_id))
        if entry is not None and entry.stopped is stopped:
            entry.active = False
            entry.expires = monotonic() + QUERY_TOKEN_TTL_SECONDS


class _QueryCancelled(Exception):
    """The client no longer needs this read-only query."""


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise _QueryCancelled()


async def _cancellable_query(request: Request, operation: Callable[[Callable[[], bool]], Any],
                             stopped: Event | None = None) -> Any:
    """Stop worker scans cooperatively when the request disconnects or is cancelled.

    A SQLite page already executing is allowed to finish. No connection is
    interrupted from another thread and no scientific archive state is changed.
    """
    stopped = stopped if stopped is not None else Event()
    error = None
    result = None

    async def watch_disconnect():
        while not stopped.is_set():
            if await request.is_disconnected():
                stopped.set()
                return
            await anyio.sleep(DISCONNECT_POLL_SECONDS)

    try:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(watch_disconnect)
            try:
                result = await anyio.to_thread.run_sync(lambda: operation(stopped.is_set), abandon_on_cancel=True)
            except Exception as exc:
                error = exc
            finally:
                tasks.cancel_scope.cancel()
    finally:
        # Also covers cancellation of the host ASGI task while a worker runs.
        stopped.set()
    if isinstance(error, (_QueryCancelled, QueryCancelledError)):
        raise HTTPException(499, "Query cancelled because the client disconnected") from error
    if error is not None:
        raise error
    return result


def wire(value: Any, key: str = "") -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        result = {k: wire(v, k) for k, v in value.items()}
        for field in ("value", "native_value"):
            scientific_value = value.get(field)
            if (isinstance(scientific_value, int) and not isinstance(scientific_value, bool)
                    and abs(scientific_value) > JS_SAFE_INTEGER):
                result[field + "_encoding"] = "decimal_integer"
        return result
    if isinstance(value, (list, tuple)):
        return [wire(v, key) for v in value]
    if (key.endswith("_ns") or key in {"valid_from", "valid_until"}) and isinstance(value, int):
        return str(value)
    if (key in {"value", "native_value", "display_value", "archive_policy_value", "stored_raw_value", "processed_value"}
            and isinstance(value, int)
            and not isinstance(value, bool) and abs(value) > JS_SAFE_INTEGER):
        return str(value)
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def instant(value: str | int | None) -> int | None:
    if value is None:
        return None
    # Decimal strings have an explicit nanosecond unit in this API contract.
    return parse_ns(int(value) if isinstance(value, str) and re.fullmatch(r"-?\d+", value) else value)


class CancelQuery(BaseModel):
    query_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class ExplorerQuery(BaseModel):
    query_id: str | None = Field(default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    channels: list[str] = Field(min_length=1, max_length=32)
    start: str | None = None
    end: str | None = None
    mode: Literal["native", "at", "series", "latest"] = "native"
    timestamp: str | None = None
    step_seconds: float = Field(1.0, gt=0)
    max_points: int = Field(1200, ge=12, le=10_000)
    analysis: AnalysisProfile | None = None
    display_values: Literal["processed", "raw"] | None = None
    manual_flags_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ObservationPage(ExplorerQuery):
    page_size: int = Field(100, ge=1, le=1000)
    cursor: str | None = Field(None, max_length=4096)
    qc_filter: Literal['all', 'accepted', '1', '2', '3', '4', '9', 'unavailable'] = 'all'


_CURSOR_SECRET = secrets.token_bytes(32)


def _cursor_encode(value):
    payload = json.dumps(value, separators=(',', ':')).encode()
    return base64.urlsafe_b64encode(hmac.digest(_CURSOR_SECRET, payload, 'sha256') + payload).decode()


def _cursor_decode(value):
    try:
        encoded = base64.urlsafe_b64decode(value)
        signature, payload = encoded[:32], encoded[32:]
        if not hmac.compare_digest(signature, hmac.digest(_CURSOR_SECRET, payload, 'sha256')):
            raise ValueError()
        return json.loads(payload)
    except (ValueError, TypeError, UnicodeError):
        raise HTTPException(422, 'The observation cursor expired or is invalid. Return to the first page.')


def _observation_page(archive, request, cancelled=None):
    with storage.ObservationReader(archive.root) as reader:
        return _observation_page_with_reader(archive, request, cancelled, reader)


def _observation_page_with_reader(archive, request, cancelled=None, reader=None):
    if len(request.channels) != 1:
        raise ValueError('Choose one channel for the observation browser.')
    keys, left, right, timestamp, step = _prepare(archive, request)
    channel = keys[0]
    identity = request.model_dump(exclude={'cursor', 'page_size', 'max_points', 'query_id'})
    binding = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    snapshot = reader.manual_flags
    fingerprint = _fingerprint(archive, snapshot.revision)
    _check_manual_revision(request, snapshot.revision)
    cursor = _cursor_decode(request.cursor) if request.cursor else None
    if cursor and (cursor.get('binding') != binding or cursor.get('fingerprint') != fingerprint):
        raise HTTPException(409, 'The archive or query changed. Return to the first page to continue.')
    start = left
    if cursor and cursor.get('timestamp_ns') is not None and request.analysis is None:
        start = cursor['timestamp_ns']
        if request.mode == 'series':
            start += step
    rows = _iter_values(archive, channel, request, start, right, timestamp, step,
                        include_untimed=True, cancelled=cancelled, reader=reader)
    skipping = bool(cursor and request.mode == 'native')
    selected = []
    inspector = _PolicyInspector(archive, request.analysis)
    for row in rows:
        _check_cancelled(cancelled)
        if request.analysis is not None and cursor and request.mode == 'series' and row['timestamp_ns'] <= cursor['timestamp_ns']:
            continue
        if skipping:
            current = [row.get('segment_uuid'), row.get('sample_id'), row.get('record_id')]
            if current == cursor['identity']:
                skipping = False
            continue
        if cursor and request.mode in {'at', 'latest'}:
            break
        if request.display_values:
            row = _display_columns(row, request, channel)
        qc = _display_quality(row)
        if request.qc_filter == 'accepted' and qc not in {1, 2}:
            continue
        if request.qc_filter == 'unavailable' and qc is not None:
            continue
        if request.qc_filter not in {'all', 'accepted', 'unavailable'} and str(qc) != request.qc_filter:
            continue
        selected.append(row)
        if len(selected) > request.page_size:
            break
    if skipping:
        raise HTTPException(409, 'The source observation changed. Return to the first page.')
    more = len(selected) > request.page_size
    selected = selected[:request.page_size]
    continuation = None
    if more and selected:
        last = selected[-1]
        continuation = _cursor_encode({'binding': binding, 'fingerprint': fingerprint,
            'timestamp_ns': last['timestamp_ns'],
            'identity': [last.get('segment_uuid'), last.get('sample_id'), last.get('record_id')]})
    if _fingerprint(archive) != fingerprint:
        raise HTTPException(409, 'Archive changed while reading observations. Return to the first page.')
    return wire({'channel': channel, 'rows': [inspector.enrich(channel, row) for row in selected],
                 'next_cursor': continuation, 'has_more': more, 'page_size': request.page_size,
                 **_analysis_metadata(request), **_manual_metadata(snapshot, channel, left, right, timestamp, request.mode)})


def _dense_instant(archive: Archive, channel: str, timestamp: int,
                   cancelled: Callable[[], bool] | None = None, *, reader=None) -> Iterator[dict]:
    """Constant-memory fallback for more than one page at the same nanosecond.

    Existing segment decoders recover logical observations; no calibration or QC
    is performed here. Ordinary reads use the public paged observation API.
    """
    snapshot = reader.manual_flags if reader is not None else load_manual_flags(archive.root)
    for info in storage.segment_candidates(archive.root, None, timestamp,
                                           timestamp + 1 if timestamp < MAX_NS else None, "event"):
        _check_cancelled(cancelled)
        config = archive._revision(info["config_digest"])
        definition = config.channels().get(channel)
        if definition is None:
            continue
        path = storage.safe_path(archive.root, info["path"])
        for encoded in storage.iter_segment_samples(archive.root, path):
            _check_cancelled(cancelled)
            if encoded["channel_key"] != channel or encoded["event_time_ns"] != timestamp:
                continue
            row = _logical_observation(encoded, info, definition)
            yield snapshot.apply(row, channel)


def _logical_observation(encoded: dict, info: dict, definition: Any) -> dict:
    """Project an existing storage decoder's row onto the public query contract."""
    row = dict(encoded)
    row.update(segment_uuid=info["segment_uuid"], stream_key=info["stream_key"],
               config_digest=info["config_digest"], value=storage.decode_value(row),
               native_value=storage.decode_value(row, "native"), units=definition.units,
               native_units=definition.calibration.input_units if definition.calibration else definition.units,
               physical=definition.physical,
               calibration_id=definition.calibration.id if definition.calibration else None)
    for field in ("value_integer", "value_real", "value_text", "value_blob",
                  "native_integer", "native_real", "native_text", "native_blob"):
        row.pop(field, None)
    return row


def iter_observations(archive: Archive, channel: str, start: int | None, end: int | None,
                      cancelled: Callable[[], bool] | None = None, *, reader=None) -> Iterator[dict]:
    """Keyset pages avoid ever-growing offset reads, including duplicate times."""
    cursor = MIN_NS if start is None else start
    while end is None or cursor < end:
        _check_cancelled(cancelled)
        page = archive.observations(channel, start=cursor, end=end, limit=PAGE_SIZE,
                                    **({'reader': reader} if reader is not None else {}))
        _check_cancelled(cancelled)
        if not page:
            break
        if len(page) < PAGE_SIZE:
            yield from page
            break
        boundary = page[-1]["event_time_ns"]
        # Defer the entire boundary timestamp, so duplicate observations are not
        # silently lost when advancing to the next page.
        if page[0]["event_time_ns"] == boundary:
            yield from _dense_instant(archive, channel, boundary, cancelled, reader=reader)
            if boundary == MAX_NS:
                break
            cursor = boundary + 1
        else:
            yield from (row for row in page if row["event_time_ns"] < boundary)
            cursor = boundary


def _untimed_observations(archive: Archive, channel: str,
                          cancelled: Callable[[], bool] | None = None) -> Iterator[dict]:
    _check_cancelled(cancelled)
    first = archive.observations(channel, limit=1)
    if not first or first[0]["event_time_ns"] is not None:
        return
    for info in storage.segment_candidates(archive.root, None, None, None, "event"):
        _check_cancelled(cancelled)
        definition = archive._revision(info["config_digest"]).channels().get(channel)
        if definition is None:
            continue
        path = storage.safe_path(archive.root, info["path"])
        for encoded in storage.iter_segment_samples(archive.root, path):
            _check_cancelled(cancelled)
            if encoded["channel_key"] == channel and encoded["event_time_ns"] is None:
                yield _logical_observation(encoded, info, definition)


def _prepare(archive: Archive, request: ExplorerQuery, *, limit_evaluated: bool = False) -> tuple[list[str], int | None, int | None, int | None, int]:
    _check_manual_revision(request, latest_revision(archive.root))
    keys = recipes.channel_keys(archive, request.analysis, request.channels)
    if request.analysis is not None:
        validate_profile(archive, request.analysis)
    left, right, timestamp = instant(request.start), instant(request.end), instant(request.timestamp)
    archive._bounds(left, right)
    if request.mode == "latest" and timestamp is None:
        timestamp = now_ns()
    step = seconds_ns(request.step_seconds)
    if step <= 0:
        raise ValueError("step_seconds must be at least one nanosecond")
    if request.mode == "at" and timestamp is None:
        raise ValueError("timestamp is required for at mode")
    if request.mode == "series" and (left is None or right is None):
        raise ValueError("start and end are required for series mode")
    return keys, left, right, timestamp, step


def _analysis_metadata(request: ExplorerQuery) -> dict:
    if request.analysis is None:
        return {}
    return {'analysis_profile_digest': profile_digest(request.analysis),
            'analysis_profile': request.analysis.model_dump(mode='json'),
            'analysis_engine_version': ENGINE_VERSION,
            **({'transformations': recipes.provenance(request.analysis)} if request.analysis.transformations else {})}


def _source_reporter(callback, counts: dict, channel: str):
    if callback is None:
        return None
    def report(detail):
        counts[channel] = detail.get('source_points', 0)
        callback({**detail, 'source_points': sum(counts.values()), 'channel': channel})
    return report


def _iter_values(archive: Archive, channel: str, request: ExplorerQuery,
                 left: int | None, right: int | None, timestamp: int | None, step: int,
                 *, include_untimed: bool = False,
                 cancelled: Callable[[], bool] | None = None, source_progress=None, reader=None) -> Iterator[dict]:
    _check_cancelled(cancelled)
    if request.analysis is not None:
        yield from iter_analysis(archive, channel, profile=request.analysis, mode=request.mode,
            start=left, end=right, timestamp=timestamp, step_seconds=request.step_seconds,
            cancelled=cancelled, progress=source_progress, include_untimed=include_untimed, reader=reader)
    elif request.mode == "native":
        if include_untimed and left is None and right is None:
            for row in _untimed_observations(archive, channel, cancelled):
                _check_cancelled(cancelled)
                yield {**row, "channel": channel, "timestamp_ns": None,
                       "method": "native", "status": "observed"}
        for row in iter_observations(archive, channel, left, right, cancelled, reader=reader):
            _check_cancelled(cancelled)
            yield {**row, "channel": channel, "timestamp_ns": row["event_time_ns"],
                   "method": "native", "status": "observed"}
    elif request.mode == "latest":
        row = archive.latest(channel, as_of=timestamp, reader=reader)
        row["event_time_ns"] = row["source_timestamps_ns"][0] if row["source_timestamps_ns"] else None
        yield row
    elif request.mode == "at":
        yield archive.at(timestamp, channels=[channel], reader=reader)[0]
    else:
        assert left is not None and right is not None
        try:
            for point in archive.iter_series(left, right, step_seconds=request.step_seconds,
                                             channels=[channel], cancelled=cancelled, reader=reader):
                _check_cancelled(cancelled)
                yield point['values'][0]
        except QueryCancelledError as exc:
            raise _QueryCancelled() from exc


class _PolicyInspector:
    """Attach immutable provenance without performing scientific processing."""

    def __init__(self, archive: Archive, profile=None):
        self.archive = archive
        self.virtual = {step.output: recipes.definition(archive, profile, step.output)
                        for step in profile.transformations} if profile else {}
        self.definitions: dict[tuple[str, str | None], Any] = {}
        self.policy_dumps: dict[tuple[str, str | None], dict] = {}
        self.source_kinds: dict[str, str] = {}
        self.segments: dict[str, dict] | None = None

    def source_kind(self, segment_uuid: str | None) -> str:
        if segment_uuid is None:
            return "unknown"
        if segment_uuid not in self.source_kinds:
            if self.segments is None:
                self.segments = {info["segment_uuid"]: info for info in storage.segment_candidates(
                    self.archive.root, None, None, None, "event")}
            info = self.segments.get(segment_uuid)
            kind = "unknown"
            if info is not None:
                path = storage.safe_path(self.archive.root, info["path"])
                if path.suffix == ".parquet":
                    kind = "dynamic"
                else:
                    from .compact import is_compact
                    with storage.segment_connection(path) as db:
                        kind = "dynamic" if is_compact(db) else "archived"
            self.source_kinds[segment_uuid] = kind
        return self.source_kinds[segment_uuid]

    def definition(self, channel: str, source: dict) -> Any:
        identity = channel, source.get("config_digest")
        if identity not in self.definitions:
            self.definitions[identity] = self.virtual.get(channel) or self.archive._policy(channel, source)
        return self.definitions[identity]

    def policy(self, channel: str, source: dict) -> dict:
        digest = source.get("config_digest")
        identity = channel, digest
        if identity not in self.policy_dumps:
            definition = self.definition(channel, source)
            self.policy_dumps[identity] = {
                "config_digest": digest,
                "calibration": definition.calibration.model_dump(mode="json") if definition.calibration else None,
                "qc": definition.qc.model_dump(mode="json"),
                "interpolation": definition.interpolation.model_dump(mode="json"),
            }
        return {**self.policy_dumps[identity], "qc_source": self.source_kind(source.get("segment_uuid"))}

    def enrich(self, channel: str, row: dict) -> dict:
        if row.get("config_digest"):
            row["processing_policy"] = self.policy(channel, row)
        if "source_records" in row:
            row["source_policies"] = [
                {"source_record": source, "processing_policy": self.policy(channel, source)}
                for source in row["source_records"]
            ]
        return row


def _anomaly(row: dict) -> bool:
    return (_display_quality(row) in (3, 4, 9) or row.get("display_value", row.get("value")) is None
            or (row.get("display_basis") != "stored_raw" and row.get("usable") is False))


def _uses_raw_display(request, channel):
    if request.mode != "native" or request.display_values != "raw":
        return False
    return request.analysis is None or all(step.output != channel for step in request.analysis.transformations)


def _display_quality(row):
    return row.get("display_qc", row.get("qc"))


def _display_columns(row, request, channel):
    result = dict(row)
    if request.mode == "native" and request.analysis is None:
        result.update(archive_policy_value=row.get("value"), archive_policy_units=row.get("units"),
                      archive_policy_qc=row.get("qc"))
    raw = _uses_raw_display(request, channel)
    result.update(display_basis="stored_raw" if raw else ("recipe" if request.analysis else "archive_query"),
                  display_value=row.get("native_value" if raw else "value"),
                  display_units=row.get("native_units" if raw else "units"),
                  display_qc=(9 if row.get("native_value") is None else result.get("archive_policy_qc"))
                  if raw else row.get("qc"))
    return result


def _annotate(archive: Archive, channel: str, rows: Iterator[dict],
              inspector: _PolicyInspector) -> Iterator[dict]:
    previous = None
    run = 0
    for index, original in enumerate(rows):
        row = dict(original)
        gap = False
        if previous is not None:
            # Evaluated values already contain the engine's authoritative gap
            # decision; never substitute the currently active channel policy.
            maximum = (inspector.definition(channel, row).interpolation.max_gap_seconds
                       if row.get("config_digest") and not row.get('analysis_profile_digest') else None)
            delta = row["timestamp_ns"] - previous["timestamp_ns"]
            gap = bool(row.get('break_before')) or (maximum is not None and delta > seconds_ns(maximum))
            discontinuity = (gap or _display_quality(row) != _display_quality(previous) or
                             _anomaly(row) or _anomaly(previous) or
                             row.get("config_digest") != previous.get("config_digest"))
            if discontinuity:
                run += 1
        row.update(_index=index, _run=run, break_before=previous is None or gap,
                   data_gap=bool((row.get("display_basis") != "stored_raw" and row.get("data_gap"))
                                 or gap or _display_quality(row) == 9 or row.get("display_value", row.get("value")) is None))
        yield row
        previous = row


def _simplify(archive: Archive, channel: str, make_rows: Callable[[], Iterator[dict]], budget: int,
              inspector: _PolicyInspector | None = None,
              cancelled: Callable[[], bool] | None = None) -> dict:
    from .explorer_summary import Reducer, node
    inspector = inspector or _PolicyInspector(archive)
    reducer = Reducer(budget, _anomaly)
    for row in _annotate(archive, channel, make_rows(), inspector):
        _check_cancelled(cancelled)
        reducer.add(node([row], _anomaly))
    _check_cancelled(cancelled)
    return {'channel': channel, 'units': archive._channel(channel).units, **reducer.result()}


def _check_manual_revision(request, revision):
    if request.manual_flags_revision is not None and request.manual_flags_revision != revision:
        raise HTTPException(409, 'Manual review changed. Refresh the review periods and run the query again.')


def _manual_metadata(snapshot, channel=None, left=None, right=None, timestamp=None, mode=None):
    flags = snapshot.flags
    if channel is not None:
        flags = [item for item in flags if item['active'] and channel in item['channels'] and
                 ((int(item['start_ns']) <= timestamp < int(item['end_ns'])) if mode in {'at', 'latest'} and timestamp is not None
                  else (right is None or int(item['start_ns']) < right) and (left is None or int(item['end_ns']) > left))]
    return {'manual_flags_revision': snapshot.revision, 'manual_flags_version': MANUAL_FLAGS_VERSION,
            'manual_flags': flags}


def _fingerprint(archive: Archive, manual_revision=None) -> str:
    revision = latest_revision(archive.root) if manual_revision is None else manual_revision
    return sha256(repr((_metadata_fingerprint(archive), MANUAL_FLAGS_VERSION, revision)).encode()).hexdigest()


def _plot_query(archive: Archive, request: ExplorerQuery, cache_root: Path,
                cancelled: Callable[[], bool] | None = None, progress=None, source_progress=None) -> dict:
    with storage.ObservationReader(archive.root) as reader:
        return _plot_query_with_reader(archive, request, cache_root, cancelled, progress, source_progress, reader)


def _plot_query_with_reader(archive: Archive, request: ExplorerQuery, cache_root: Path,
                cancelled=None, progress=None, source_progress=None, reader=None) -> dict:
    from .explorer_summary import summarize
    keys, left, right, timestamp, step = _prepare(archive, request)
    snapshot = reader.manual_flags
    _check_manual_revision(request, snapshot.revision)
    fingerprint = _fingerprint(archive, snapshot.revision)
    inspector = _PolicyInspector(archive, request.analysis)
    series = []
    processed = 0
    source_counts = {}
    for channel in keys:
        _check_cancelled(cancelled)
        signature = {'archive': str(archive.root), 'channel': channel, 'mode': request.mode,
                     'step': step if request.mode == 'series' else None,
                     'left': left if request.mode != 'native' else None,
                     'right': right if request.mode != 'native' else None,
                     'timestamp': timestamp if request.mode in {'at', 'latest'} else None}
        if request.display_values:
            signature.update(display_values=request.display_values)
        if request.analysis is not None:
            signature.update(analysis=profile_digest(request.analysis), engine=ENGINE_VERSION,
                             left=left, right=right)
        result = summarize(cache_root=cache_root, cache_key=json.dumps(signature, sort_keys=True),
            fingerprint=fingerprint, left=left, right=right, native=request.mode == 'native' and request.analysis is None,
            make_rows=lambda lo, hi: _iter_values(archive, channel, request, lo, hi, timestamp, step,
                                                 cancelled=cancelled, source_progress=_source_reporter(source_progress, source_counts, channel), reader=reader),
            annotated=lambda rows: _annotate(archive, channel,
                (_display_columns(row, request, channel) for row in rows) if request.display_values else rows,
                inspector), anomaly=_anomaly,
            budget=min(request.max_points, max(12, 10000 // len(keys))), cancelled=lambda: _check_cancelled(cancelled),
            progress=(lambda count: progress(processed + count)) if progress else None)
        processed += result['total_points']
        result.update(channel=channel, units=recipes.definition(archive, request.analysis, channel).units,
                      **_manual_metadata(snapshot, channel, left, right, timestamp, request.mode))
        if request.analysis is not None:
            if channel in request.analysis.raw_channels:
                calibration = archive._channel(channel).calibration
                if calibration:
                    result['units'] = calibration.input_units
            setting = request.analysis.channels.get(channel)
            if setting is not None:
                result.update(units=setting.output_units or result['units'], display_name=setting.display_name or channel)
        result['rows'] = [inspector.enrich(channel, row) for row in result['rows']]
        series.append(result)
    if _fingerprint(archive) != fingerprint:
        raise HTTPException(409, 'Archive changed during the query. Run it again when its writer is idle.')
    return wire({'mode': request.mode, 'series': series, 'max_points': request.max_points,
                 **_analysis_metadata(request), **_manual_metadata(snapshot)})


def _guard(operation: Callable[[], Any]) -> Any:
    try:
        return operation()
    except UnknownChannelError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _counts(total=0, timed=0, low=None, high=None) -> dict:
    return {"total": total, "timed": timed, "low": low, "high": high}


def _merge_counts(target: dict, source: dict) -> None:
    target["total"] += source["total"]
    target["timed"] += source["timed"]
    for name, choose in (("low", min), ("high", max)):
        if source[name] is not None:
            target[name] = source[name] if target[name] is None else choose(target[name], source[name])


def _sample_time_overrides(db) -> dict[int, int | None]:
    overrides = {}
    for row in db.execute("SELECT dictionary_id,payload FROM compact_dictionary WHERE kind='sample'"):
        metadata = json.loads(row["payload"])
        if "event_time_ns" in metadata:
            value = metadata["event_time_ns"]
            overrides[row["dictionary_id"]] = parse_ns(value) if value is not None else None
    return overrides


def _compact_time_expression(prefix: str, overrides: dict) -> str:
    # IDs and timestamp literals are checked integers, never source SQL text.
    branches = " ".join(f"WHEN {prefix}_profile={int(identity)} THEN {value if value is not None else 'NULL'}"
                        for identity, value in overrides.items())
    return (f"CASE WHEN {prefix}_details IS NOT NULL AND "
            f"json_type({prefix}_details,'$.event_time_ns') IS NOT NULL "
            f"THEN json_extract({prefix}_details,'$.event_time_ns') {branches} ELSE event_time_ns END")


def _sqlite_segment_counts(path) -> tuple[str, dict, dict]:
    """Aggregate only presence IDs and timestamps, never decode values or QC."""
    from .compact import is_compact
    with storage.segment_connection(path) as db:
        stream = db.execute("SELECT stream_key FROM segment_meta").fetchone()[0]
        if not is_compact(db):
            records = _counts(*db.execute("SELECT COUNT(*),COUNT(event_time_ns),MIN(event_time_ns),MAX(event_time_ns) FROM records").fetchone())
            channels = {row[0]: _counts(*row[1:]) for row in db.execute(
                "SELECT channel_key,COUNT(*),COUNT(event_time_ns),MIN(event_time_ns),MAX(event_time_ns) "
                "FROM samples GROUP BY channel_key")}
            return stream, records, channels
        definitions = list(db.execute("SELECT channel_id,channel_key FROM compact_channels ORDER BY channel_id"))
        overrides = _sample_time_overrides(db)
        terms = ["COUNT(*)", "COUNT(event_time_ns)", "MIN(event_time_ns)", "MAX(event_time_ns)"]
        for definition in definitions:
            prefix = f"c{int(definition['channel_id'])}"
            timestamp = _compact_time_expression(prefix, overrides)
            present_time = f"CASE WHEN {prefix}_sample_id IS NOT NULL THEN {timestamp} END"
            terms.extend((f"COUNT({prefix}_sample_id)", f"COUNT({present_time})",
                          f"MIN({present_time})", f"MAX({present_time})"))
        # One native scan covers all channels, including sparse/missing-valued
        # samples and exceptional per-sample timestamps from migrated archives.
        values = tuple(db.execute("SELECT " + ",".join(terms) + " FROM records").fetchone())
        channels = {definition["channel_key"]: _counts(*values[4 + index * 4:8 + index * 4])
                    for index, definition in enumerate(definitions)}
        return stream, _counts(*values[:4]), channels


def _parquet_segment_counts(path) -> tuple[str, dict, dict]:
    from .columnar import _arrow
    pa, pq = _arrow()
    import pyarrow.compute as pc
    with storage.segment_connection(path) as db:
        stream = db.execute("SELECT stream_key FROM segment_meta").fetchone()[0]
        definitions = list(db.execute("SELECT channel_id,channel_key FROM compact_channels ORDER BY channel_id"))
        overrides = _sample_time_overrides(db)
    records = _counts()
    channels = {definition["channel_key"]: _counts() for definition in definitions}
    with pq.ParquetFile(path) as parquet:
        names = parquet.schema_arrow.names
        def statistics(group, name):
            return group.column(names.index(name)).statistics
        def footer_times(group):
            stats = statistics(group, "event_time_ns")
            if stats is None or stats.null_count is None:
                return None
            timed = group.num_rows - stats.null_count
            if timed and not stats.has_min_max:
                return None
            return _counts(group.num_rows, timed, stats.min if timed else None, stats.max if timed else None)
        for group_index in range(parquet.num_row_groups):
            group = parquet.metadata.row_group(group_index)
            record_counts = footer_times(group)
            complete = record_counts is not None
            footer_channels = {}
            for definition in definitions:
                prefix = f"c{int(definition['channel_id'])}"
                sample_stats = statistics(group, prefix + "_sample_id")
                detail_stats = statistics(group, prefix + "_details")
                if sample_stats is None or sample_stats.null_count is None:
                    complete = False
                    break
                present = group.num_rows - sample_stats.null_count
                if present == 0:
                    footer_channels[definition["channel_key"]] = _counts()
                elif (not overrides and record_counts is not None and
                      detail_stats is not None and detail_stats.null_count == group.num_rows and
                      (present == group.num_rows or record_counts["timed"] == 0 or
                       (record_counts["timed"] == group.num_rows and record_counts["low"] == record_counts["high"]))):
                    footer_channels[definition["channel_key"]] = _counts(
                        present, present if record_counts["timed"] else 0,
                        record_counts["low"], record_counts["high"])
                    if present == group.num_rows:
                        footer_channels[definition["channel_key"]] = dict(record_counts)
                else:
                    complete = False
                    break
            if complete:
                _merge_counts(records, record_counts)
                for key, counts in footer_channels.items():
                    _merge_counts(channels[key], counts)
                continue
            columns = ["event_time_ns"]
            for definition in definitions:
                prefix = f"c{int(definition['channel_id'])}"
                columns.extend(prefix + suffix for suffix in ("_sample_id", "_profile", "_details"))
            # Footer statistics cannot identify conditional sparse coverage.
            # Read bounded narrow Arrow batches, excluding values and payloads.
            for batch in parquet.iter_batches(batch_size=65_536, row_groups=[group_index], columns=columns):
                base = batch.column(batch.schema.get_field_index("event_time_ns"))
                extrema = pc.min_max(base).as_py()
                _merge_counts(records, _counts(len(base), len(base) - base.null_count, extrema["min"], extrema["max"]))
                for definition in definitions:
                    prefix = f"c{int(definition['channel_id'])}"
                    sample_ids = batch.column(batch.schema.get_field_index(prefix + "_sample_id"))
                    times = base
                    profiles = batch.column(batch.schema.get_field_index(prefix + "_profile"))
                    for identity, timestamp in overrides.items():
                        mask = pc.fill_null(pc.equal(profiles, identity), False)
                        times = pc.if_else(mask, pa.scalar(timestamp, type=pa.int64()), times)
                    details = batch.column(batch.schema.get_field_index(prefix + "_details"))
                    if details.null_count < len(details):
                        values = times.to_pylist()
                        for index, text in enumerate(details.to_pylist()):
                            if text is not None:
                                metadata = json.loads(text)
                                if "event_time_ns" in metadata:
                                    values[index] = metadata["event_time_ns"]
                        times = pa.array(values, type=pa.int64())
                    selected = pc.filter(times, pc.is_valid(sample_ids))
                    extrema = pc.min_max(selected).as_py()
                    _merge_counts(channels[definition["channel_key"]], _counts(
                        len(selected), len(selected) - selected.null_count, extrema["min"], extrema["max"]))
    return stream, records, channels


def _aggregate_metadata(archive: Archive) -> dict:
    result = archive.archive_info()
    channel_counts = {channel["key"]: _counts() for channel in result["channels"]}
    stream_counts = {}
    for path in storage.segment_paths(archive.root):
        stream, records, channels = (_parquet_segment_counts(path) if path.suffix == ".parquet"
                                     else _sqlite_segment_counts(path))
        _merge_counts(stream_counts.setdefault(stream, _counts()), records)
        for key, counts in channels.items():
            _merge_counts(channel_counts.setdefault(key, _counts()), counts)
    coverage = {key: {"start_ns": item["low"], "end_ns": item["high"] + 1 if item["high"] is not None else None,
                      "count": item["timed"], "untimed_count": item["total"] - item["timed"]}
                for key, item in channel_counts.items()}
    streams = {}
    for key, item in stream_counts.items():
        span = item["high"] - item["low"] if item["low"] is not None else 0
        streams[key] = {"start_ns": item["low"], "end_ns": item["high"] + 1 if item["high"] is not None else None,
                        "count": item["total"], "timed_count": item["timed"], "untimed_count": item["total"] - item["timed"],
                        "measured_hz": (item["timed"] - 1) * 1e9 / span if span > 0 else None,
                        "measured_hz_kind": "coverage_estimate"}
    return wire({**result, "coverage": coverage, "streams": streams, "coverage_end_semantics": "exclusive",
                 "qc_source": "IAS read-side adapter: dynamic stateless QC for compact storage; archived QC results for legacy storage",
                 "metadata_detail": "full", "coverage_status": "exact"})


@dataclass
class _MetadataEntry:
    lock: Any = field(default_factory=Lock)
    fingerprint: tuple | None = None
    result: dict | None = None


_METADATA_CACHE: OrderedDict[str, _MetadataEntry] = OrderedDict()
_METADATA_CACHE_LOCK = Lock()
_METADATA_CACHE_SIZE = 8


def _metadata_fingerprint(archive: Archive) -> tuple:
    paths = [archive.root / "instruments.toml", archive.root / "format.json", archive.root / "catalog.sqlite",
             *sorted((archive.root / "revisions").glob("*.toml")), *storage.segment_paths(archive.root)]
    paths.extend(path.with_name(path.name + "-wal") for path in list(paths) if path.suffix == ".sqlite")
    result = []
    for path in paths:
        try:
            stat = path.stat()
            # Read-only SQLite connections may create/remove an empty WAL.
            # Its presence carries no committed data and must not thrash caches.
            if path.name.endswith("-wal") and stat.st_size == 0:
                result.append((str(path), None))
            else:
                result.append((str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        except FileNotFoundError:
            result.append((str(path), None))
    return tuple(result)


_METADATA_DISK_SCHEMA = 1
_METADATA_DISK_FILES = 32
_METADATA_DISK_BYTES = 32 * 1024 * 1024
_METADATA_FILE_BYTES = 8 * 1024 * 1024
_METADATA_OVERVIEW_SEGMENTS = 100_000
_METADATA_DISK_LOCK = Lock()


def _metadata_file(archive: Archive, cache_root: Path) -> Path:
    return Path(cache_root) / 'metadata' / (sha256(str(archive.root).encode()).hexdigest() + '.json')


def _metadata_stamp(fingerprint: tuple) -> str:
    return sha256(repr(fingerprint).encode()).hexdigest()


def _metadata_streams(archive: Archive) -> tuple[set[str], dict[str, set[str]]]:
    # Instrument descriptions prefer the active installation and can omit its
    # retired streams. Historical channel coverage must include every revision.
    streams, channels = set(), {}
    for config, _active in archive._configurations():
        for instrument in config.instruments:
            for stream in instrument.streams:
                streams.add(stream.key)
                for channel in stream.channels:
                    channels.setdefault(channel.key, set()).add(stream.key)
    return streams, channels


def _valid_exact_metadata(value: Any, archive: Archive) -> bool:
    """A disposable cache cannot substitute malformed or unrelated statistics."""
    if not isinstance(value, dict):
        return False
    required = {'archive', 'instruments', 'channels', 'coverage', 'streams',
                'coverage_end_semantics', 'qc_source', 'metadata_detail', 'coverage_status'}
    if set(value) != required or value.get('metadata_detail') != 'full' or value.get('coverage_status') != 'exact':
        return False
    if value.get('coverage_end_semantics') != 'exclusive' or not isinstance(value.get('qc_source'), str):
        return False
    seed = wire(archive.archive_info())
    if any(value.get(name) != seed[name] for name in ('archive', 'instruments', 'channels')):
        return False
    coverage, streams = value.get('coverage'), value.get('streams')
    if not isinstance(coverage, dict) or not isinstance(streams, dict):
        return False
    if set(coverage) != {channel['key'] for channel in seed['channels']}:
        return False
    declared, _ = _metadata_streams(archive)
    if not set(streams).issubset(declared):
        return False

    def count(value):
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    def bounds(item, timed):
        low, high = item.get('start_ns'), item.get('end_ns')
        if not timed:
            return low is None and high is None
        if not isinstance(low, str) or not isinstance(high, str):
            return False
        if not re.fullmatch(r'-?\d+', low) or not re.fullmatch(r'-?\d+', high):
            return False
        return MIN_NS <= int(low) < int(high) <= MAX_NS + 1

    for item in coverage.values():
        if not isinstance(item, dict) or set(item) != {'start_ns', 'end_ns', 'count', 'untimed_count'}:
            return False
        if not count(item['count']) or not count(item['untimed_count']) or not bounds(item, item['count']):
            return False
    for item in streams.values():
        if not isinstance(item, dict) or set(item) != {'start_ns', 'end_ns', 'count', 'timed_count', 'untimed_count', 'measured_hz', 'measured_hz_kind'}:
            return False
        if any(not count(item[name]) for name in ('count', 'timed_count', 'untimed_count')):
            return False
        if item['count'] != item['timed_count'] + item['untimed_count'] or not bounds(item, item['timed_count']):
            return False
        hz = item['measured_hz']
        if hz is not None and (isinstance(hz, bool) or not isinstance(hz, (int, float)) or not math.isfinite(hz) or hz < 0):
            return False
        if item['measured_hz_kind'] != 'coverage_estimate':
            return False
    return True


def _load_exact_metadata(archive: Archive, fingerprint: tuple, cache_root: Path | None) -> dict | None:
    if cache_root is None:
        return None
    path = _metadata_file(archive, cache_root)
    try:
        if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > _METADATA_FILE_BYTES:
            return None
        with path.open('rb') as stream:
            encoded = stream.read(_METADATA_FILE_BYTES + 1)
        if len(encoded) > _METADATA_FILE_BYTES:
            return None
        saved = json.loads(encoded)
        if not isinstance(saved, dict) or set(saved) != {'schema_version', 'archive_root', 'fingerprint', 'metadata_sha256', 'metadata'}:
            return None
        if type(saved['schema_version']) is not int or saved['schema_version'] != _METADATA_DISK_SCHEMA or saved['archive_root'] != str(archive.root) or saved['fingerprint'] != _metadata_stamp(fingerprint):
            return None
        payload = json.dumps(saved['metadata'], sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        if sha256(payload).hexdigest() != saved['metadata_sha256'] or not _valid_exact_metadata(saved['metadata'], archive):
            return None
        return saved['metadata']
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        # These files are optional accelerators, never the archive of record.
        return None


def _save_exact_metadata(archive: Archive, fingerprint: tuple, result: dict, cache_root: Path | None) -> None:
    if cache_root is None:
        return
    path = _metadata_file(archive, cache_root)
    temporary = path.with_name('.' + uuid4().hex + '.tmp')
    try:
        payload = json.dumps(result, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        saved = {'schema_version': _METADATA_DISK_SCHEMA, 'archive_root': str(archive.root),
                 'fingerprint': _metadata_stamp(fingerprint), 'metadata_sha256': sha256(payload).hexdigest(),
                 'metadata': result}
        encoded = json.dumps(saved, separators=(',', ':'), allow_nan=False).encode()
        if len(encoded) > _METADATA_FILE_BYTES:
            return
        with _METADATA_DISK_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink() or path.parent.is_symlink():
                return
            with temporary.open('xb') as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
            files = sorted((item for item in path.parent.glob('*.json')
                            if re.fullmatch(r'[a-f0-9]{64}\.json', item.name) and not item.is_symlink()),
                           key=lambda item: item.stat().st_mtime_ns, reverse=True)
            total = 0
            for index, item in enumerate(files):
                total += item.stat().st_size
                if item != path and (index >= _METADATA_DISK_FILES or total > _METADATA_DISK_BYTES):
                    item.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _metadata_cached(archive: Archive, fingerprint: tuple, cache_root: Path | None) -> dict | None:
    """Nonblocking peek: opening a page must never queue behind an exact scan."""
    with _METADATA_CACHE_LOCK:
        entry = _METADATA_CACHE.get(str(archive.root))
    if entry is not None and entry.lock.acquire(blocking=False):
        try:
            if entry.fingerprint == fingerprint and entry.result is not None:
                return deepcopy(entry.result)
        finally:
            entry.lock.release()
    return _load_exact_metadata(archive, fingerprint, cache_root)


def _overview_from_catalog(archive: Archive) -> dict:
    """Use published record bounds; never open or aggregate a segment here."""
    seed = archive.archive_info()
    stream_keys, channel_streams = _metadata_streams(archive)
    published = {}
    valid = False
    complete = True
    message = 'Stream bounds shown; exact channel coverage has not been loaded.'
    catalog = archive.root / 'catalog.sqlite'
    try:
        if catalog.is_symlink():
            raise ValueError('The segment catalog is a symbolic link')
        catalog = storage.safe_path(archive.root, 'catalog.sqlite')
        with storage.connect_read(catalog) as db:
            rows = list(db.execute('SELECT path,stream_key,record_count,sample_count,min_event_time_ns,max_event_time_ns,sealed FROM segments LIMIT ?',
                                   (_METADATA_OVERVIEW_SEGMENTS + 1,)))
        if len(rows) > _METADATA_OVERVIEW_SEGMENTS:
            raise ValueError('Too many published segment entries')
        known = set()
        for row in rows:
            path = row['path']
            if not isinstance(path, str) or path in known or row['stream_key'] not in stream_keys:
                raise ValueError('Invalid published segment identity')
            candidate = storage.safe_path(archive.root, path)
            if not path.startswith('streams/') or candidate.suffix not in {'.sqlite', '.parquet'} or not candidate.is_file():
                raise ValueError('Unavailable published segment')
            known.add(path)
            if any(not isinstance(row[name], int) or row[name] < 0 for name in ('record_count', 'sample_count')) or row['sealed'] not in (0, 1):
                raise ValueError('Invalid published segment counts')
            low, high = row['min_event_time_ns'], row['max_event_time_ns']
            if (low is None) != (high is None) or (low is not None and (not isinstance(low, int) or not isinstance(high, int) or not MIN_NS <= low <= high <= MAX_NS)):
                raise ValueError('Invalid published segment bounds')
            item = published.setdefault(row['stream_key'], {'low': None, 'high': None, 'records': 0, 'sealed': True})
            item['records'] += row['record_count']
            item['sealed'] = item['sealed'] and bool(row['sealed'])
            if low is not None:
                item['low'] = low if item['low'] is None else min(item['low'], low)
                item['high'] = high if item['high'] is None else max(item['high'], high)
        actual = {path.relative_to(archive.root).as_posix() for path in storage.segment_paths(archive.root)}
        complete = known == actual
        valid = True
        if not complete or any(not item['sealed'] for item in published.values()):
            message = 'Published stream bounds may be incomplete or changing. Load detailed coverage for exact channel statistics.'
    except (OSError, ValueError, TypeError, KeyError, sqlite3.DatabaseError):
        published = {}
        message = 'Published stream bounds are unavailable. Load detailed coverage to inspect exact channel coverage.'
    coverage = {}
    for channel in seed['channels']:
        candidates = [published[key] for key in channel_streams.get(channel['key'], ()) if key in published]
        low = min((item['low'] for item in candidates if item['low'] is not None), default=None)
        high = max((item['high'] for item in candidates if item['high'] is not None), default=None)
        status = 'estimated' if valid else 'unknown'
        coverage[channel['key']] = {'start_ns': low, 'end_ns': high + 1 if high is not None else None,
            'count': None, 'untimed_count': None, 'status': status, 'coverage_basis': 'stream_record_bounds'}
    streams = {}
    for key in stream_keys:
        item = published.get(key)
        low, high = (item['low'], item['high']) if item else (None, None)
        streams[key] = {'start_ns': low, 'end_ns': high + 1 if high is not None else None,
            'count': item['records'] if item is not None and complete else None,
            'published_record_count': item['records'] if item is not None else None,
            'timed_count': None, 'untimed_count': None,
            'measured_hz': None, 'measured_hz_kind': 'not_loaded',
            'status': 'estimated' if valid else 'unknown'}
    return wire({**seed, 'coverage': coverage, 'streams': streams, 'metadata_detail': 'overview',
        'coverage_status': 'estimated' if valid else 'unknown', 'coverage_message': message,
        'coverage_end_semantics': 'exclusive',
        'qc_source': 'IAS read-side adapter: dynamic stateless QC for compact storage; archived QC results for legacy storage'})


def _metadata_overview(archive: Archive, cache_root: Path | None = None) -> dict:
    fingerprint = _metadata_fingerprint(archive)
    cached = _metadata_cached(archive, fingerprint, cache_root)
    if cached is not None and _metadata_fingerprint(archive) == fingerprint:
        cached.update(metadata_detail='overview', coverage_status='exact',
                      coverage_message='Exact coverage reused from previously computed statistics.')
        return cached
    result = _overview_from_catalog(archive)
    if _metadata_fingerprint(archive) != fingerprint:
        result.update(coverage_status='estimated',
            coverage_message='The archive changed while loading published bounds. Refresh or load detailed coverage.')
    return result


def _metadata(archive: Archive, cache_root: Path | None = None) -> dict:
    """Singleflight exact statistics, reused across backend restarts when valid."""
    key = str(archive.root)
    with _METADATA_CACHE_LOCK:
        entry = _METADATA_CACHE.setdefault(key, _MetadataEntry())
        _METADATA_CACHE.move_to_end(key)
    with entry.lock:
        fingerprint = _metadata_fingerprint(archive)
        if entry.fingerprint != fingerprint or entry.result is None:
            result = _load_exact_metadata(archive, fingerprint, cache_root)
            if result is None:
                result = _aggregate_metadata(archive)
            if _metadata_fingerprint(archive) == fingerprint:
                entry.fingerprint, entry.result = fingerprint, result
            else:
                return result
        result = deepcopy(entry.result)
        _save_exact_metadata(archive, fingerprint, result, cache_root)
    with _METADATA_CACHE_LOCK:
        while len(_METADATA_CACHE) > _METADATA_CACHE_SIZE:
            expired = next((name for name, item in _METADATA_CACHE.items() if not item.lock.locked()), None)
            if expired is None:
                break
            del _METADATA_CACHE[expired]
    return result


CSV_FIELDS = ["channel", "timestamp_ns", "event_time_ns", "receive_time_ns", "value", "units",
              "qc", "native_value", "native_units", "method", "status", "usable", "reason",
              "segment_uuid", "record_id", "sample_id", "source_timestamps_ns", "source_records"]
ANALYSIS_CSV_FIELDS = ['analysis_profile_digest', 'source_qc', 'source_qc_results',
                       'output_qc', 'output_qc_results', 'analysis_context']


MANUAL_CSV_FIELDS = ['manual_flags_revision', 'manual_qc', 'manual_flags', 'source_manual_flags',
                     'original_qc', 'original_qc_results', 'original_source_qc', 'original_source_qc_results']


def csv_fields(request, snapshot):
    display = ["display_basis", "display_value", "display_units", "display_qc",
               "stored_raw_value", "stored_raw_units", "archive_policy_value", "archive_policy_units",
               "archive_policy_qc", "processed_value", "processed_units"] if request.display_values else []
    return CSV_FIELDS + display + (ANALYSIS_CSV_FIELDS if request.analysis is not None else []) + (
        MANUAL_CSV_FIELDS if snapshot.revision != EMPTY_REVISION else [])


def _csv_rows(archive: Archive, request: ExplorerQuery, prepared: tuple,
              cancelled: Callable[[], bool] | None = None, progress=None, source_progress=None, manual_flags=None) -> Iterator[str]:
    with storage.ObservationReader(archive.root, manual_flags=manual_flags) as reader:
        yield from _csv_rows_with_reader(archive, request, prepared, cancelled, progress, reader, source_progress)


def _csv_rows_with_reader(archive: Archive, request: ExplorerQuery, prepared: tuple,
              cancelled=None, progress=None, reader=None, source_progress=None) -> Iterator[str]:
    keys, left, right, timestamp, step = prepared
    output = io.StringIO()
    _check_manual_revision(request, reader.manual_flags.revision)
    writer = csv.DictWriter(output, fieldnames=csv_fields(request, reader.manual_flags), extrasaction='ignore')
    writer.writeheader()
    yield output.getvalue()
    output.seek(0)
    output.truncate(0)
    count = 0
    last_progress = monotonic()
    source_counts = {}
    for channel in keys:
        for row in _iter_values(archive, channel, request, left, right, timestamp, step,
                                include_untimed=True, cancelled=cancelled, reader=reader,
                                source_progress=_source_reporter(source_progress, source_counts, channel)):
            _check_cancelled(cancelled)
            if reader.manual_flags.revision != EMPTY_REVISION:
                row = {**row, "manual_flags_revision": reader.manual_flags.revision}
            if request.display_values:
                row = _display_columns(row, request, channel)
                row.update(stored_raw_value=row.get("native_value"), stored_raw_units=row.get("native_units"),
                           processed_value=row.get("value"), processed_units=row.get("units"))
            row = wire(row)
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                             for key, value in row.items()})
            count += 1
            if progress and (count == 1 or monotonic() - last_progress >= .25):
                progress(count)
                last_progress = monotonic()
            if output.tell() >= 65536:
                yield output.getvalue()
                output.seek(0)
                output.truncate(0)
    if output.tell():
        yield output.getvalue()
    if progress:
        progress(count)


def _record_preview(archive: Archive, path: Any, record_id: int) -> tuple[dict, bytes, int] | None:
    """Read one exact record; SQLite and retained-source previews are bounded."""
    from . import compact
    with storage.segment_connection(path) as db:
        if path.suffix == ".parquet":
            from .columnar import iter_physical_rows
            physical = next((row for row in iter_physical_rows(path) if row["record_id"] == record_id), None)
            original = compact.decode_record(db, physical) if physical else None
            size = len(original["native_payload"]) if original and original.get("native_payload") is not None else None
        else:
            # Select a prefix of the BLOB in SQLite rather than loading the whole
            # source record to construct a short browser preview.
            columns = [row["name"] for row in db.execute("PRAGMA table_info(records)")
                       if row["name"] != "native_payload"]
            projection = ",".join('"' + column.replace('"', '""') + '"' for column in columns)
            physical = db.execute(f"SELECT {projection},substr(native_payload,1,?) AS native_payload,"
                                  "length(native_payload) AS preview_payload_size FROM records WHERE record_id=?",
                                  (PAYLOAD_PREVIEW_BYTES, record_id)).fetchone()
            if physical is None:
                return None
            size = physical["preview_payload_size"]
            original = compact.decode_record(db, physical) if compact.is_compact(db) else dict(physical)
        if original is None:
            return None
        if original.get("native_payload") is None and original.get("source_byte_offset") is not None:
            provenance = original["source_provenance"]
            provenance = json.loads(provenance) if isinstance(provenance, str) else provenance
            size = original["source_byte_length"]
            offset = original["source_byte_offset"]
            if size < 0 or offset < 0:
                raise ValueError("Invalid native source byte range")
            with storage.safe_path(archive.root, provenance["retained_path"]).open("rb") as source:
                if offset + size > source.seek(0, 2):
                    raise ValueError("Native source byte range exceeds retained file")
                source.seek(offset)
                preview = source.read(min(size, PAYLOAD_PREVIEW_BYTES))
        else:
            payload = original.get("native_payload") or b""
            preview = payload[:PAYLOAD_PREVIEW_BYTES]
            size = len(payload) if size is None else size
        for field in ("native_payload", "preview_payload_size", "source_byte_offset", "source_byte_length"):
            original.pop(field, None)
        return original, preview, size


def _record(archive: Archive, stream: str, segment_uuid: str, record_id: int) -> dict:
    for info in storage.segment_candidates(archive.root, stream, None, None, "event"):
        if info["segment_uuid"] != segment_uuid:
            continue
        path = storage.safe_path(archive.root, info["path"])
        found = _record_preview(archive, path, record_id)
        if found is None:
            continue
        row, preview, size = found
        for field in ("source_timestamp", "source_provenance", "diagnostics"):
            if isinstance(row.get(field), str):
                row[field] = json.loads(row[field])
        row.update(segment_uuid=segment_uuid, stream_key=stream,
                   native_payload=base64.b64encode(preview).decode("ascii"),
                   native_payload_encoding="base64", payload_size_bytes=size,
                   payload_truncated=size > len(preview),
                   payload_preview=preview.decode("utf-8", errors="replace"))
        definitions = archive._revision(info["config_digest"]).channels()
        # Identity, not timestamp, joins raw records to decoded observations.
        inspector = _PolicyInspector(archive)
        row["observations"] = [
            inspector.enrich(encoded["channel_key"],
                             _logical_observation(encoded, info, definitions[encoded["channel_key"]]))
            for encoded in storage.iter_segment_samples(archive.root, path)
            if encoded["record_id"] == record_id
        ]
        return wire(row)
    raise HTTPException(404, "record identity was not found in this archive and stream")

def create_science_router(resolve_archive: Callable[[str], Archive], *, cache_root: Path | None = None) -> APIRouter:
    router = APIRouter(prefix="/explorer/archives/{archive_id}", tags=["Explorer scientific queries"])
    cache_root = Path(cache_root or Path(tempfile.gettempdir()) / 'ias-explorer-query-cache-v2')
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='ias-query')
    jobs = OrderedDict()
    jobs_lock = Lock()

    @asynccontextmanager
    async def query_lifespan(_app):
        try:
            yield
        finally:
            with jobs_lock:
                for job in jobs.values():
                    job['stopped'].set()
            await anyio.to_thread.run_sync(lambda: executor.shutdown(wait=True, cancel_futures=True))
    router.lifespan_context = query_lifespan

    def snapshot(job):
        return {key: value for key, value in job.items() if key not in {'stopped', 'future', 'updated'}}

    @router.get("/metadata")
    def metadata(archive_id: str, detail: Literal["full", "overview"] = "full") -> dict:
        return _guard(lambda: (_metadata_overview if detail == "overview" else _metadata)(resolve_archive(archive_id), cache_root))

    @router.post('/observations')
    async def observations(archive_id: str, request: ObservationPage, http_request: Request):
        stopped = _register_query_token(archive_id, request.query_id) if request.query_id else None
        try:
            return await _cancellable_query(http_request,
                lambda cancelled: _guard(lambda: _observation_page(resolve_archive(archive_id), request, cancelled)), stopped)
        finally:
            if request.query_id and stopped is not None:
                _finish_query_token(archive_id, request.query_id, stopped)

    @router.post("/query")
    async def query(archive_id: str, request: ExplorerQuery, http_request: Request) -> dict:
        stopped = _register_query_token(archive_id, request.query_id) if request.query_id is not None else None
        try:
            return await _cancellable_query(http_request,
                lambda cancelled: _guard(lambda: _plot_query(resolve_archive(archive_id), request, cache_root, cancelled)), stopped)
        finally:
            if request.query_id is not None and stopped is not None:
                _finish_query_token(archive_id, request.query_id, stopped)

    @router.post('/query/start', status_code=202)
    async def start_query(archive_id: str, request: ExplorerQuery):
        # Resolve/validate before accepting a background operation. Queued work
        # retains this archive object even if the GUI later changes its catalog.
        def prepare_background():
            selected_archive = resolve_archive(archive_id)
            _guard(lambda: _prepare(selected_archive, request))
            return selected_archive
        archive = await anyio.to_thread.run_sync(prepare_background)
        stopped = _register_query_token(archive_id, request.query_id) if request.query_id else Event()
        with jobs_lock:
            now = monotonic()
            for key in list(jobs):
                if jobs[key]['status'] in {'completed', 'failed', 'cancelled'} and (len(jobs) >= 8 or now - jobs[key]['updated'] > 300):
                    del jobs[key]
            if sum(job['status'] in {'queued', 'running'} for job in jobs.values()) >= 8:
                if request.query_id:
                    _finish_query_token(archive_id, request.query_id, stopped)
                raise HTTPException(429, 'Explorer is busy with other queries. Cancel unused queries and retry.')
            job = {'job_id': uuid4().hex, 'archive_id': archive_id, 'status': 'queued',
                   'phase': 'queued', 'processed_points': 0, 'stopped': stopped, 'updated': now}
            if request.mode == 'series':
                _, lo, hi, _, step = _prepare(archive, request)
                job['total_points'] = ((hi - lo + step - 1) // step) * len(request.channels)
            jobs[job['job_id']] = job

        def run():
            def progress(count):
                with jobs_lock:
                    job.update(processed_points=count, updated=monotonic())
            def source_progress(detail):
                with jobs_lock:
                    job.update(processed_source_points=detail.get('source_points', 0),
                               phase=detail.get('phase', 'processing'), updated=monotonic())
            try:
                _check_cancelled(stopped.is_set)
                with jobs_lock:
                    job.update(status='running', phase='reading')
                if request.analysis is None:
                    result = _plot_query(archive, request, cache_root, stopped.is_set, progress)
                else:
                    result = _plot_query(archive, request, cache_root, stopped.is_set, progress, source_progress)
                _check_cancelled(stopped.is_set)
                with jobs_lock:
                    job.update(status='completed', phase='complete', result=result,
                               processed_points=sum(item['total_points'] for item in result['series']))
            except (_QueryCancelled, QueryCancelledError):
                with jobs_lock:
                    job.update(status='cancelled', phase='cancelled')
            except Exception as exc:
                with jobs_lock:
                    job.update(status='failed', phase='failed', error=str(exc.detail if isinstance(exc, HTTPException) else exc))
            finally:
                with jobs_lock:
                    job['updated'] = monotonic()
                if request.query_id:
                    _finish_query_token(archive_id, request.query_id, stopped)
        job['future'] = executor.submit(run)
        return snapshot(job)

    def find_job(archive_id, job_id):
        job = jobs.get(job_id)
        if job is None or job['archive_id'] != archive_id:
            raise HTTPException(404, 'Query result expired. Run the query again.')
        return job

    @router.get('/query/jobs/{job_id}')
    async def query_status(archive_id: str, job_id: str):
        with jobs_lock:
            return snapshot(find_job(archive_id, job_id))

    @router.post('/query/jobs/{job_id}/cancel')
    async def cancel_job(archive_id: str, job_id: str):
        with jobs_lock:
            job = find_job(archive_id, job_id)
            job['stopped'].set()
            if job['status'] == 'queued':
                job.update(status='cancelled', phase='cancelled')
            return snapshot(job)

    @router.post("/query/cancel")
    async def cancel_query(archive_id: str, request: CancelQuery) -> dict:
        # Pure in-memory cancellation stays responsive even while scientific
        # workers occupy the thread pool. Unknown IDs are intentionally
        # idempotent; no archive data or filesystem paths are exposed.
        _cancel_query_token(archive_id, request.query_id)
        return {"query_id": request.query_id, "cancelled": True}

    @router.get("/record")
    def record(archive_id: str, stream: str, segment_uuid: str, record_id: int = Query(ge=1)) -> dict:
        return _guard(lambda: _record(resolve_archive(archive_id), stream, segment_uuid, record_id))

    @router.get("/export.csv")
    def export(archive_id: str, channels: list[str] = Query(min_length=1, max_length=32), start: str | None = None,
               end: str | None = None, mode: Literal["native", "at", "series", "latest"] = "native",
               timestamp: str | None = None, step_seconds: float = Query(1.0, gt=0)) -> StreamingResponse:
        request = ExplorerQuery(channels=channels, start=start, end=end, mode=mode,
                                timestamp=timestamp, step_seconds=step_seconds)
        archive = resolve_archive(archive_id)
        prepared = _guard(lambda: _prepare(archive, request))
        return StreamingResponse(_csv_rows(archive, request, prepared), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="ias-export.csv"'})

    return router
