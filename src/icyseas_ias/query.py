"""Bounded read-only queries shared by Python, CLI, and HTTP clients."""

from __future__ import annotations

from pathlib import Path
from contextlib import nullcontext
from itertools import groupby
from typing import Any, Callable, Iterable, Iterator

from . import storage
from .config import load_config
from .interpolation import evaluate, seconds_ns
from .timeutil import now_ns, parse_ns

MAX_RESULTS = 10_000
SERIES_SOURCE_PAGE = 1000


class UnknownChannelError(ValueError):
    """The active archive configuration does not declare the channel."""


class QueryCancelledError(RuntimeError):
    """A streaming query was explicitly cancelled by its caller."""


def _dump(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _manual_definitions(rows):
    """Union annotation definitions without confusing source and output flags."""
    flags = {}
    for row in rows:
        if row is not None:
            for flag in row.get("source_manual_flags", []) + row.get("manual_flags", []):
                flags[flag["id"]] = flag
    return list(flags.values())


def _manual_barriers(snapshot, channel, left, right, allowed):
    """Return reviewed intervals that prevent traversing a source-time gap."""
    if not snapshot.has_flags or left is None or right is None or left == right:
        return []
    return [flag for flag in snapshot.overlapping(channel, min(left, right), max(left, right))
            if flag["flag"] not in allowed]


def _manual_barrier(snapshot, channel, left, right, allowed):
    return bool(_manual_barriers(snapshot, channel, left, right, allowed))


def _manual_evaluation(reader, channel, result, sources, allowed=(1, 2)):
    """Overlay requested-time QC and retain source annotation provenance."""
    from .manual_flags import EMPTY_REVISION
    snapshot = reader.manual_flags
    if snapshot.revision == EMPTY_REVISION:
        return result
    result = dict(result)
    if result.get("value") is None and result.get("qc") is None:
        result["qc"] = 9
    selected = [row for row in sources if row is not None and
                row.get("event_time_ns") in result.get("source_timestamps_ns", [])]
    target = result.get("timestamp_ns")
    barriers = [flag for row in selected for flag in
                _manual_barriers(snapshot, channel, row.get("event_time_ns"), target, allowed)]
    result["source_manual_flags"] = _manual_definitions(selected + [{"source_manual_flags": barriers}])
    result["manual_flags_revision"] = snapshot.revision
    originals = [row.get("original_source_qc", row.get("original_qc", row.get("qc", 2))) for row in selected]
    if originals:
        result["original_source_qc"] = max(originals)
        result["original_source_qc_results"] = [row.get("original_source_qc_results", row.get("original_qc_results", row.get("qc_results", {}))) for row in selected]
    if barriers:
        result.update(value=None, status="unavailable", usable=False, qc=9,
                      reason="manual_flag_boundary", data_gap=True)
    result = snapshot.apply(result, channel, timefield="timestamp_ns")
    if result.get("qc") in (3, 4, 9):
        result["usable"] = False
    return result


class QueryService:
    """Open a portable archive directory for bounded scientific reads.

    Configuration is read for each operation so a long-lived HTTP process can
    discover newly activated revisions. Historical samples use their immutable
    revision's units and interpolation policy.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        load_config(storage.safe_path(self.root, "instruments.toml"))

    @classmethod
    def open(cls, root: str | Path) -> QueryService:
        return cls(root)

    @property
    def config(self) -> Any:
        return load_config(storage.safe_path(self.root, "instruments.toml"))

    def archive_info(self) -> dict[str, Any]:
        config = self.config
        return {"archive": _dump(config.archive), "instruments": self.instruments(), "channels": self.channels()}

    def instruments(self) -> list[dict[str, Any]]:
        instruments = {}
        for config, active in self._configurations():
            for instrument in config.instruments:
                identity = (instrument.key, instrument.device_uuid, instrument.installation_uuid)
                instruments.setdefault(identity, {**_dump(instrument), "active": active})
        return list(instruments.values())

    def _configurations(self) -> list[tuple[Any, bool]]:
        return [(self.config, True)] + [
            (self._revision(path.stem), False)
            for path in sorted(storage.safe_path(self.root, "revisions").glob("*.toml"))
        ]

    def channels(self) -> list[dict[str, Any]]:
        channels: dict[str, dict[str, Any]] = {}
        for config, active in self._configurations():
            for instrument in config.instruments:
                for stream in instrument.streams:
                    for channel in stream.channels:
                        channels.setdefault(channel.key, {**_dump(channel), "instrument_key": instrument.key,
                                                          "stream_key": stream.key, "active": active})
        return list(channels.values())

    def _channel(self, key: str, config: Any = None) -> Any:
        configurations = [config or self.config]
        if config is None:
            configurations += [self._revision(path.stem)
                               for path in sorted(storage.safe_path(self.root, "revisions").glob("*.toml"))]
        for candidate in configurations:
            for instrument in candidate.instruments:
                for stream in instrument.streams:
                    for channel in stream.channels:
                        if channel.key == key:
                            return channel
        raise UnknownChannelError(f"unknown channel: {key}")

    def _revision(self, digest: str) -> Any:
        return storage.load_revision(self.root, digest)

    def _policy(self, channel: str, row: dict[str, Any] | None, fallback: Any = None) -> Any:
        if row and row.get("config_digest"):
            return self._channel(channel, self._revision(row["config_digest"]))
        return fallback or self._channel(channel)

    @staticmethod
    def _bounds(start: int | str | None, end: int | str | None) -> tuple[int | None, int | None]:
        left = parse_ns(start) if start is not None else None
        right = parse_ns(end) if end is not None else None
        if left is not None and right is not None and left >= right:
            raise ValueError("start must be before end; intervals are start-inclusive, end-exclusive")
        return left, right

    @staticmethod
    def _limits(limit: int, offset: int, time_basis: str) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RESULTS:
            raise ValueError(f"limit must be an integer from 1 to {MAX_RESULTS}")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        if time_basis not in ("event", "receive"):
            raise ValueError("time_basis must be 'event' or 'receive'")

    def records(self, stream: str | None = None, start: int | str | None = None,
                end: int | str | None = None, time_basis: str = "event",
                limit: int = 1000, offset: int = 0) -> list[dict[str, Any]]:
        self._limits(limit, offset, time_basis)
        left, right = self._bounds(start, end)
        if stream is not None and stream not in {
            s.key for config, _ in self._configurations() for i in config.instruments for s in i.streams
        }:
            raise ValueError(f"unknown stream: {stream}")
        return storage.read_records(self.root, stream=stream, start=left, end=right,
                                    time_basis=time_basis, limit=limit, offset=offset)

    def observations(self, channel: str, start: int | str | None = None,
                     end: int | str | None = None, time_basis: str = "event",
                     limit: int = 1000, offset: int = 0, *,
                     reader: storage.ObservationReader | None = None) -> list[dict[str, Any]]:
        if reader is not None:
            if reader.root != self.root:
                raise ValueError("The read context belongs to another archive")
        else:
            self._channel(channel)
        self._limits(limit, offset, time_basis)
        left, right = self._bounds(start, end)
        return storage.read_observations(self.root, channel=channel, start=left, end=right,
                                         time_basis=time_basis, limit=limit, offset=offset, _reader=reader)

    def _evaluate(self, channel: str, timestamp_ns: int, *, latest: bool = False, fallback: Any = None, reader=None) -> dict[str, Any]:
        if reader is None:
            with storage.ObservationReader(self.root) as context:
                return self._evaluate(channel, timestamp_ns, latest=latest, fallback=fallback, reader=context)
        before, after = reader.neighbors(channel, timestamp_ns)
        policy = self._policy(channel, before or after, fallback)
        result = evaluate(channel, timestamp_ns, policy.interpolation, before, after,
                          units=policy.units, latest=latest)
        return _manual_evaluation(reader, channel, result, [before, after], policy.interpolation.allowed_qc_flags)

    def latest(self, channel: str, as_of: int | str | None = None, *,
               reader: storage.ObservationReader | None = None) -> dict[str, Any]:
        if reader is not None and reader.root != self.root:
            raise ValueError("The read context belongs to another archive")
        fallback = self._channel(channel)
        return self._evaluate(channel, now_ns() if as_of is None else parse_ns(as_of), latest=True, fallback=fallback, reader=reader)

    def _channel_keys(self, channels: Iterable[str] | None) -> list[str]:
        keys = [channel["key"] for channel in self.channels()] if channels is None else list(channels)
        if not keys:
            raise ValueError("at least one channel is required")
        if len(keys) != len(set(keys)):
            raise ValueError("channels must not contain duplicates")
        if len(keys) > MAX_RESULTS:
            raise ValueError(f"a query may return at most {MAX_RESULTS} evaluated values")
        for key in keys:
            self._channel(key)
        return keys

    def at(self, timestamp: int | str, channels: Iterable[str] | None = None, *,
           reader: storage.ObservationReader | None = None) -> list[dict[str, Any]]:
        if reader is not None and reader.root != self.root:
            raise ValueError("The read context belongs to another archive")
        instant = parse_ns(timestamp)
        keys = self._channel_keys(channels)
        definitions = {key: self._channel(key) for key in keys}
        with (nullcontext(reader) if reader is not None else storage.ObservationReader(self.root)) as context:
            return [self._evaluate(channel, instant, fallback=definitions[channel], reader=context) for channel in keys]

    def series(self, start: int | str, end: int | str, step_seconds: float = 1.0,
               channels: Iterable[str] | None = None) -> list[dict[str, Any]]:
        left, right = self._bounds(start, end)
        assert left is not None and right is not None
        step = seconds_ns(step_seconds)
        if step <= 0:
            raise ValueError("step_seconds must be positive and at least one nanosecond")
        keys = self._channel_keys(channels)
        count = (right - left + step - 1) // step
        if count * len(keys) > MAX_RESULTS:
            raise ValueError(f"series exceeds {MAX_RESULTS} evaluated values; reduce the range or channels or increase spacing")
        return list(self.iter_series(left, right, step_seconds, keys))

    def iter_processed(self, profile, *, mode: str = "series", start=None, end=None,
                       timestamp=None, step_seconds=1, channels=None,
                       cancelled=None, progress=None, include_untimed=False):
        """Stream versioned retrieval products through the shared Python engine.

        Rows are emitted per channel. The same profile and operation-local read
        context serve every selected channel; raw acquisition products remain
        available through observations/records and are never rewritten.
        """
        from .analysis import iter_analysis, validate_profile
        profile = validate_profile(self, profile)
        from .recipes import channel_keys
        keys = channel_keys(self, profile, channels)
        with storage.ObservationReader(self.root) as reader:
            for key in keys:
                yield from iter_analysis(self, key, profile=profile, mode=mode,
                    start=start, end=end, timestamp=timestamp, step_seconds=step_seconds,
                    cancelled=cancelled, progress=progress, include_untimed=include_untimed,
                    reader=reader)

    def _series_sources(self, channel: str, start: int,
                        check: Callable[[], None], *, reader=None,
                        end: int | None = None) -> Iterator[dict[str, Any]]:
        """Stream one authoritative neighbor per distinct source timestamp.

        Discard the last timestamp in a full page until its whole duplicate
        group is available. A dense group uses the same bounded reverse lookup
        as scalar evaluation instead of loading every duplicate into memory.
        """
        cursor = start
        while cursor <= 2**63 - 1:
            check()
            read = lambda channel, **options: storage.read_observations(self.root, channel, _reader=reader, **options)
            page = read(channel, start=cursor, end=end, limit=SERIES_SOURCE_PAGE)
            check()
            if not page:
                return
            full = len(page) == SERIES_SOURCE_PAGE
            boundary = page[-1]["event_time_ns"]
            if full and page[0]["event_time_ns"] == boundary:
                # read_observations(reverse=True, limit=1) first chooses the
                # highest acquisition number within each segment, then uses
                # acquisition time/number and segment UUID across segments.
                champion = read(
                    channel, start=boundary,
                    end=boundary + 1 if boundary < 2**63 - 1 else None,
                    limit=1, reverse=True)
                check()
                if champion:
                    yield champion[0]
                cursor = boundary + 1
                continue
            completed = page if not full else (row for row in page if row["event_time_ns"] < boundary)
            for _, group in groupby(completed, key=lambda row: row["event_time_ns"]):
                check()
                per_segment = {}
                for row in group:
                    previous = per_segment.get(row["segment_uuid"])
                    if previous is None or row["acquisition_number"] > previous["acquisition_number"]:
                        per_segment[row["segment_uuid"]] = row
                yield max(per_segment.values(), key=lambda row: (
                    row["acquisition_time_ns"], row["acquisition_number"], row["segment_uuid"]))
            if not full:
                return
            cursor = boundary

    def iter_series(self, start: int | str, end: int | str, step_seconds: float = 1.0,
                    channels: Iterable[str] | None = None,
                    cancelled: Callable[[], bool] | None = None, *,
                    reader: storage.ObservationReader | None = None) -> Iterator[dict[str, Any]]:
        if reader is not None and reader.root != self.root:
            raise ValueError("The read context belongs to another archive")
        with (nullcontext(reader) if reader is not None else storage.ObservationReader(self.root)) as context:
            yield from self._iter_series(start, end, step_seconds, channels, cancelled, reader=context)

    def _iter_series(self, start: int | str, end: int | str, step_seconds: float = 1.0,
                     channels: Iterable[str] | None = None,
                     cancelled: Callable[[], bool] | None = None, *,
                     reader: storage.ObservationReader) -> Iterator[dict[str, Any]]:
        """Evaluate an arbitrarily long exact grid with bounded source pages.

        Only the materialized ``series`` interface limits total results. This
        iterator keeps adjacent source observations per channel and reuses each
        immutable revision policy. It calls the same evaluator as ``at``;
        failed observations, revision boundaries, and duplicate-time choices
        therefore retain their scientific meaning. The grid is always anchored
        to the original integer-nanosecond start, never a page boundary.
        """
        left, right = self._bounds(start, end)
        assert left is not None and right is not None
        step = seconds_ns(step_seconds)
        if step <= 0:
            raise ValueError("step_seconds must be positive and at least one nanosecond")
        keys = self._channel_keys(channels)

        def check():
            if cancelled is not None and cancelled():
                raise QueryCancelledError("Query cancelled")

        check()
        fallback = {key: self._channel(key) for key in keys}
        policies = {}
        cursors = {}
        count = (right - left + step - 1) // step
        # Sparse grids should seek their immediate indexed neighbors, rather
        # than decode every intervening high-rate observation. Keep the source
        # cursor for dense grids and arbitrarily long nanosecond grids.
        streams = {stream.key for config in reader.configurations
                   for stream in config.streams().values()
                   if any(channel.key in keys for channel in stream.channels)}
        source_rows = sum(info["record_count"] for info in reader.candidates(None, left, right, "event")
                          if info["stream_key"] in streams)
        if count * len(keys) * 8 < source_rows:
            for timestamp in range(left, right, step):
                check()
                values = []
                for key in keys:
                    before, after = reader.neighbors(key, timestamp)
                    anchor = before or after
                    identity = key, anchor.get("config_digest") if anchor else None
                    if identity not in policies:
                        policies[identity] = self._policy(key, anchor, fallback[key])
                    policy = policies[identity]
                    result = evaluate(key, timestamp, policy.interpolation, before, after, units=policy.units)
                    values.append(_manual_evaluation(reader, key, result, [before, after], policy.interpolation.allowed_qc_flags))
                yield {"timestamp_ns": timestamp, "values": values}
            return
        try:
            for key in keys:
                check()
                before = storage.read_observations(self.root, key, end=left + 1,
                                                    limit=1, reverse=True, _reader=reader)
                source = self._series_sources(key, left + 1, check, reader=reader)
                cursors[key] = [before[0] if before and before[0]["event_time_ns"] is not None else None,
                                next(source, None), source]
            for timestamp in range(left, right, step):
                check()
                values = []
                for key in keys:
                    before, after, source = cursors[key]
                    while after is not None and after["event_time_ns"] <= timestamp:
                        before, after = after, next(source, None)
                    cursors[key][0], cursors[key][1] = before, after
                    anchor = before or after
                    digest = anchor.get("config_digest") if anchor else None
                    identity = key, digest
                    if identity not in policies:
                        policies[identity] = self._policy(key, anchor, fallback[key])
                    policy = policies[identity]
                    result = evaluate(key, timestamp, policy.interpolation, before, after, units=policy.units)
                    values.append(_manual_evaluation(reader, key, result, [before, after], policy.interpolation.allowed_qc_flags))
                yield {"timestamp_ns": timestamp, "values": values}
        finally:
            for _, _, source in cursors.values():
                source.close()
