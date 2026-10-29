"""Bounded read-only queries shared by Python, CLI, and HTTP clients."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from . import storage
from .config import load_config
from .interpolation import evaluate, seconds_ns
from .timeutil import now_ns, parse_ns

MAX_RESULTS = 10_000


class UnknownChannelError(ValueError):
    """The active archive configuration does not declare the channel."""


def _dump(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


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
                     limit: int = 1000, offset: int = 0) -> list[dict[str, Any]]:
        self._channel(channel)
        self._limits(limit, offset, time_basis)
        left, right = self._bounds(start, end)
        return storage.read_observations(self.root, channel=channel, start=left, end=right,
                                         time_basis=time_basis, limit=limit, offset=offset)

    def _evaluate(self, channel: str, timestamp_ns: int, *, latest: bool = False, fallback: Any = None) -> dict[str, Any]:
        before, after = storage.neighbors(self.root, channel, timestamp_ns)
        policy = self._policy(channel, before or after, fallback)
        return evaluate(channel, timestamp_ns, policy.interpolation, before, after,
                        units=policy.units, latest=latest)

    def latest(self, channel: str, as_of: int | str | None = None) -> dict[str, Any]:
        fallback = self._channel(channel)
        return self._evaluate(channel, now_ns() if as_of is None else parse_ns(as_of), latest=True, fallback=fallback)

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

    def at(self, timestamp: int | str, channels: Iterable[str] | None = None) -> list[dict[str, Any]]:
        instant = parse_ns(timestamp)
        keys = self._channel_keys(channels)
        definitions = {key: self._channel(key) for key in keys}
        return [self._evaluate(channel, instant, fallback=definitions[channel]) for channel in keys]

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
        definitions = {key: self._channel(key) for key in keys}
        return [{"timestamp_ns": timestamp,
                 "values": [self._evaluate(channel, timestamp, fallback=definitions[channel]) for channel in keys]}
                for timestamp in range(left, right, step)]
