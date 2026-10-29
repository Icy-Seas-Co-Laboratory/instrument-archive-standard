"""Scientific read-side adapter for Explorer; the TAS query service owns evaluation.

Plots have a per-channel hard point budget. CSV iterates the unsimplified query.
Nanoseconds cross the JSON boundary as decimal strings, including nested sources.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import math
import re
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Event, Lock
from time import monotonic
from numbers import Real
from typing import Any, Literal

import anyio

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import storage
from .archive import Archive
from .interpolation import seconds_ns
from .query import MAX_RESULTS, UnknownChannelError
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
    if isinstance(error, _QueryCancelled):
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
    if (key in {"value", "native_value"} and isinstance(value, int)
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


def _dense_instant(archive: Archive, channel: str, timestamp: int,
                   cancelled: Callable[[], bool] | None = None) -> Iterator[dict]:
    """Constant-memory fallback for more than one page at the same nanosecond.

    Existing segment decoders recover logical observations; no calibration or QC
    is performed here. Ordinary reads use the public paged observation API.
    """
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
            yield _logical_observation(encoded, info, definition)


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
                      cancelled: Callable[[], bool] | None = None) -> Iterator[dict]:
    """Keyset pages avoid ever-growing offset reads, including duplicate times."""
    cursor = MIN_NS if start is None else start
    while end is None or cursor < end:
        _check_cancelled(cancelled)
        page = archive.observations(channel, start=cursor, end=end, limit=PAGE_SIZE)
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
            yield from _dense_instant(archive, channel, boundary, cancelled)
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
    keys = archive._channel_keys(request.channels)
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
    if limit_evaluated and request.mode == "series":
        assert left is not None and right is not None
        count = (right - left + step - 1) // step
        if count * len(keys) > MAX_RESULTS:
            raise ValueError(f"series exceeds {MAX_RESULTS} evaluated values; reduce the range or channels or increase spacing")
    return keys, left, right, timestamp, step


def _iter_values(archive: Archive, channel: str, request: ExplorerQuery,
                 left: int | None, right: int | None, timestamp: int | None, step: int,
                 *, include_untimed: bool = False,
                 cancelled: Callable[[], bool] | None = None) -> Iterator[dict]:
    _check_cancelled(cancelled)
    if request.mode == "native":
        if include_untimed and left is None and right is None:
            for row in _untimed_observations(archive, channel, cancelled):
                _check_cancelled(cancelled)
                yield {**row, "channel": channel, "timestamp_ns": None,
                       "method": "native", "status": "observed"}
        for row in iter_observations(archive, channel, left, right, cancelled):
            _check_cancelled(cancelled)
            yield {**row, "channel": channel, "timestamp_ns": row["event_time_ns"],
                   "method": "native", "status": "observed"}
    elif request.mode == "latest":
        row = archive.latest(channel, as_of=timestamp)
        row["event_time_ns"] = row["source_timestamps_ns"][0] if row["source_timestamps_ns"] else None
        yield row
    elif request.mode == "at":
        yield archive.at(timestamp, channels=[channel])[0]
    else:
        assert left is not None and right is not None
        for value in range(left, right, step):
            _check_cancelled(cancelled)
            yield archive.at(value, channels=[channel])[0]


class _PolicyInspector:
    """Attach immutable provenance without performing scientific processing."""

    def __init__(self, archive: Archive):
        self.archive = archive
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
            self.definitions[identity] = self.archive._policy(channel, source)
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
    return row.get("qc") in (3, 4, 9) or row.get("value") is None or row.get("usable") is False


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
                       if row.get("config_digest") else None)
            delta = row["timestamp_ns"] - previous["timestamp_ns"]
            gap = maximum is not None and delta > seconds_ns(maximum)
            discontinuity = (gap or row.get("qc") != previous.get("qc") or
                             _anomaly(row) or _anomaly(previous) or
                             row.get("config_digest") != previous.get("config_digest"))
            if discontinuity:
                run += 1
        row.update(_index=index, _run=run, break_before=previous is None or gap,
                   data_gap=bool(row.get("data_gap") or gap or row.get("qc") == 9 or row.get("value") is None))
        yield row
        previous = row


def _simplify(archive: Archive, channel: str, make_rows: Callable[[], Iterator[dict]], budget: int,
              inspector: _PolicyInspector | None = None,
              cancelled: Callable[[], bool] | None = None) -> dict:
    _check_cancelled(cancelled)
    inspector = inspector or _PolicyInspector(archive)
    total, anomalies, low, high = 0, Counter(), None, None
    for row in make_rows():
        _check_cancelled(cancelled)
        total += 1
        timestamp = row["timestamp_ns"]
        low = timestamp if low is None else min(low, timestamp)
        high = timestamp if high is None else max(high, timestamp)
        if _anomaly(row):
            anomalies[str(row.get("qc"))] += 1
    _check_cancelled(cancelled)
    if total <= budget:
        chosen = []
        for row in _annotate(archive, channel, make_rows(), inspector):
            _check_cancelled(cancelled)
            chosen.append(row)
    else:
        bucket_count = max(1, budget // 6)
        buckets: dict[int, dict[str, dict]] = {}
        for row in _annotate(archive, channel, make_rows(), inspector):
            _check_cancelled(cancelled)
            # Rank buckets ensure bounded output even for repeated timestamps.
            bucket = min(bucket_count - 1, row["_index"] * bucket_count // total)
            candidates = buckets.setdefault(bucket, {})
            candidates.setdefault("first", row)
            candidates["last"] = row
            value = row.get("value")
            if isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value):
                if "min" not in candidates or value < candidates["min"]["value"]:
                    candidates["min"] = row
                if "max" not in candidates or value > candidates["max"]["value"]:
                    candidates["max"] = row
            if _anomaly(row):
                candidates.setdefault("anomaly", row)
            if row.get("data_gap"):
                candidates.setdefault("gap", row)
        selected = {row["_index"]: row for bucket in buckets.values() for row in bucket.values()}
        chosen = [selected[index] for index in sorted(selected)]
    retained = Counter(str(row.get("qc")) for row in chosen if _anomaly(row))
    previous = None
    for row in chosen:
        row["break_before"] = previous is None or row["_run"] != previous["_run"]
        previous = row
    for row in chosen:
        row.pop("_index", None)
        row.pop("_run", None)
    return {"channel": channel, "units": archive._channel(channel).units,
            "rows": chosen, "total_points": total, "returned_points": len(chosen),
            "downsampled": total > len(chosen), "omitted_anomalies": sum((anomalies - retained).values()),
            "omitted_anomaly_counts": dict(anomalies - retained),
            "anomaly_counts": dict(anomalies), "start_ns": low,
            "end_ns": high + 1 if high is not None else None}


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
                 "qc_source": "TAS read-side adapter: dynamic stateless QC for compact storage; archived QC results for legacy storage"})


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
                result.append((str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            result.append((str(path), None))
    return tuple(result)


def _metadata(archive: Archive) -> dict:
    """Singleflight cache; active appends/config revisions invalidate by stat."""
    key = str(archive.root)
    with _METADATA_CACHE_LOCK:
        entry = _METADATA_CACHE.setdefault(key, _MetadataEntry())
        _METADATA_CACHE.move_to_end(key)
    with entry.lock:
        fingerprint = _metadata_fingerprint(archive)
        if entry.fingerprint != fingerprint or entry.result is None:
            result = _aggregate_metadata(archive)
            # A write during aggregation must never become a persistent cache.
            if _metadata_fingerprint(archive) == fingerprint:
                entry.fingerprint, entry.result = fingerprint, result
            else:
                return result
        result = deepcopy(entry.result)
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


def _csv_rows(archive: Archive, request: ExplorerQuery, prepared: tuple) -> Iterator[str]:
    keys, left, right, timestamp, step = prepared
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    yield output.getvalue()
    output.seek(0)
    output.truncate(0)
    for channel in keys:
        for row in _iter_values(archive, channel, request, left, right, timestamp, step, include_untimed=True):
            row = wire(row)
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                             for key, value in row.items()})
            yield output.getvalue()
            output.seek(0)
            output.truncate(0)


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

def create_science_router(resolve_archive: Callable[[str], Archive]) -> APIRouter:
    router = APIRouter(prefix="/explorer/archives/{archive_id}", tags=["Explorer scientific queries"])

    @router.get("/metadata")
    def metadata(archive_id: str) -> dict:
        return _guard(lambda: _metadata(resolve_archive(archive_id)))

    @router.post("/query")
    async def query(archive_id: str, request: ExplorerQuery, http_request: Request) -> dict:
        def run(cancelled):
            _check_cancelled(cancelled)
            archive = resolve_archive(archive_id)
            keys, left, right, timestamp, step = _prepare(archive, request, limit_evaluated=True)
            series = []
            inspector = _PolicyInspector(archive)
            for channel in keys:
                _check_cancelled(cancelled)
                make_rows = lambda: _iter_values(archive, channel, request, left, right, timestamp, step,
                                                cancelled=cancelled)
                result = _simplify(archive, channel, make_rows, request.max_points, inspector, cancelled)
                enriched = []
                for row in result["rows"]:
                    _check_cancelled(cancelled)
                    enriched.append(inspector.enrich(channel, row))
                result["rows"] = enriched
                series.append(result)
            _check_cancelled(cancelled)
            return wire({"mode": request.mode, "series": series, "max_points": request.max_points})
        stopped = _register_query_token(archive_id, request.query_id) if request.query_id is not None else None
        try:
            return await _cancellable_query(http_request, lambda cancelled: _guard(lambda: run(cancelled)), stopped)
        finally:
            if request.query_id is not None and stopped is not None:
                _finish_query_token(archive_id, request.query_id, stopped)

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
                                 headers={"Content-Disposition": 'attachment; filename="tas-export.csv"'})

    return router
