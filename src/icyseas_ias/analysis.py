"""Versioned, read-only retrieval processing with explicit scientific context.

Profiles are analysis products. They do not replace historical archive policies,
raw values, acquisition timestamps, or source flags.
"""
from __future__ import annotations

from collections import Counter, OrderedDict, deque
from contextlib import nullcontext
from hashlib import sha256
import json
import math
from numbers import Real
from statistics import median
from time import monotonic
from typing import Any, Callable, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from .config import InterpolationConfig, QCConfig
from .interpolation import evaluate, seconds_ns
from .qc import QCProcessor
from .query import QueryCancelledError, _manual_barrier, _manual_barriers, _manual_definitions
from .timeutil import now_ns, parse_ns
from .transformations import calibrate_scalar
from . import recipes, storage

ENGINE_VERSION = "tas-analysis-2"
QCFlag = Literal[1, 2, 3, 4, 9]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SmoothingConfig(StrictModel):
    method: Literal["none", "mean", "median", "lowpass"] = "none"
    window_seconds: float | None = Field(default=None, gt=0, le=31_536_000)
    alignment: Literal["centered", "trailing"] = "centered"
    min_samples: int = Field(default=1, ge=1, le=1_000_000)
    max_gap_seconds: float | None = Field(default=None, gt=0, le=31_536_000)
    time_constant_seconds: float | None = Field(default=None, gt=0, le=31_536_000)
    warmup_seconds: float | None = Field(default=None, ge=0, le=157_680_000)

    @model_validator(mode="after")
    def valid_method(self):
        if self.method in {"mean", "median"} and self.window_seconds is None:
            raise ValueError("Time-window mean/median smoothing requires window_seconds")
        if self.method == "lowpass":
            if self.time_constant_seconds is None or self.max_gap_seconds is None:
                raise ValueError("Low-pass filtering requires time_constant_seconds and max_gap_seconds")
        if self.window_seconds is not None:
            seconds_ns(self.window_seconds)
        for value in (self.max_gap_seconds, self.time_constant_seconds, self.warmup_seconds):
            if value is not None:
                seconds_ns(value)
        return self


class AggregationConfig(StrictModel):
    method: Literal["mean", "median", "min", "max"] = "mean"
    window_seconds: float = Field(gt=0, le=31_536_000)
    alignment: Literal["centered", "trailing"] = "centered"
    min_samples: int = Field(default=1, ge=1, le=1_000_000)

    @field_validator("window_seconds")
    @classmethod
    def exact_window(cls, value):
        seconds_ns(value)
        return value


class ChannelAnalysis(StrictModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=256)
    output_units: str | None = Field(default=None, min_length=1, max_length=128)
    scale: float = 1.0
    offset: float = 0.0
    input_qc_flags: list[QCFlag] = Field(default_factory=lambda: [1, 2])
    smoothing: SmoothingConfig = Field(default_factory=SmoothingConfig)
    interpolation: InterpolationConfig | None = None
    aggregation: AggregationConfig | None = None
    flags: QCConfig | None = None

    @field_validator("input_qc_flags")
    @classmethod
    def valid_input_flags(cls, value):
        if not value or len(set(value)) != len(value):
            raise ValueError("Input quality flags must be nonempty and unique")
        if 9 in value:
            raise ValueError("Missing source samples cannot be eligible filter inputs")
        return value

    @model_validator(mode="after")
    def explicit_units(self):
        if (self.scale != 1 or self.offset != 0) and self.output_units is None:
            raise ValueError("A numeric conversion requires explicit output_units")
        if self.aggregation is not None and self.interpolation is not None:
            raise ValueError("Choose output aggregation or interpolation, not both")
        return self


class AnalysisProfile(StrictModel):
    schema_version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    channels: dict[str, ChannelAnalysis] = Field(default_factory=dict, max_length=1000)

    raw_channels: list[str] = Field(default_factory=list, max_length=1000)
    transformations: list[recipes.TransformationStep] = Field(default_factory=list, max_length=64)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if not self.raw_channels:
            value.pop("raw_channels", None)
        if not self.transformations:
            value.pop("transformations", None)
        return value


def profile_digest(profile: AnalysisProfile | dict, *, engine_version: str = ENGINE_VERSION) -> str:
    """Hash a profile with its execution engine, or verify a recorded revision.

    Historical engine identities are accepted only for immutable-store integrity
    checks. Retrieval always uses the current engine and its default digest.
    """
    profile = AnalysisProfile.model_validate(profile)
    payload = json.dumps({"engine": engine_version, "profile": profile.model_dump(mode="json"),
                          **recipes.provenance(profile)},
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(payload.encode()).hexdigest()


def validate_profile(archive, profile: AnalysisProfile | dict) -> AnalysisProfile:
    profile = AnalysisProfile.model_validate(profile)
    definitions = {channel["key"]: channel for channel in archive.channels()}
    if len(set(profile.raw_channels)) != len(profile.raw_channels) or set(profile.raw_channels) - definitions.keys():
        raise ValueError("Raw channels must be unique stored channels")
    steps, _ = recipes.resolve(archive, profile) if profile.transformations else ({}, {})
    definitions.update({key: recipes.definition(archive, profile, key).model_dump() for key in steps})
    for key, setting in profile.channels.items():
        if key not in definitions:
            raise ValueError(f"Unknown analysis channel: {key}")
        definition = definitions[key]
        if key in steps:
            if setting.scale != 1 or setting.offset != 0 or setting.output_units:
                raise ValueError(f"{key}: use a separate transformation step to change output units")
            if steps[key].stage == "derived" and setting.smoothing.method != "none":
                raise ValueError(f"{key}: derived calculations follow smoothing; configure smoothing on their inputs")
        numeric = definition["value_type"] in {"float64", "float32", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64"}
        if not numeric and (setting.smoothing.method != "none" or setting.aggregation is not None or setting.scale != 1 or setting.offset != 0):
            raise ValueError(f"{key}: smoothing and numeric conversion require a scalar numeric channel")
        if not numeric and setting.interpolation and setting.interpolation.method not in {"none", "nearest", "previous"}:
            raise ValueError(f"{key}: linear interpolation requires a scalar numeric channel")
        if not numeric and setting.flags and (setting.flags.gross_range or setting.flags.rate_of_change or setting.flags.flatline):
            raise ValueError(f"{key}: numeric quality tests require a scalar numeric channel")
    return profile


def _quality(flags):
    flags = list(flags)
    return next((flag for flag in (9, 4, 3, 2) if flag in flags), 1 if flags else 2)


def _finite(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _window(timestamp, seconds, alignment):
    width = seconds_ns(seconds)
    left = width if alignment == "trailing" else width // 2
    return timestamp - left, timestamp + (width - left if alignment == "centered" else 0)


def _identity(row):
    return {name: row.get(name) for name in ("segment_uuid", "record_id", "sample_id", "config_digest", "calibration_revision")}


class _Run:
    """One channel's operation-local read and filter state."""
    def __init__(self, archive, channel, setting, reader, check, progress):
        self.archive, self.channel, self.setting = archive, channel, setting
        self.reader, self.check, self.progress = reader, check, progress
        self.count = 0
        self.reported = monotonic()
        self.cache = OrderedDict()
        self.policies = {}
        self.window_buffer = deque()
        self.window_buffer_bounds = None
        self.source_channel = channel
        self.transform = None
        self.virtual_definition = None
        self.use_native = False
        self.review_channels = (channel,)

    def report(self, phase="reading", force=False):
        self.check()
        if self.progress and (force or monotonic() - self.reported >= .25):
            self.progress({"source_points": self.count, "phase": phase})
            self.reported = monotonic()

    def policy(self, row=None):
        if self.virtual_definition is not None:
            return self.virtual_definition
        digest = row.get("config_digest") if row else None
        if digest not in self.policies:
            self.policies[digest] = self.archive._policy(self.channel, row)
        return self.policies[digest]

    def raw(self, left=None, right=None):
        if left is None:
            bounds = [info["min_event_time_ns"] for info in self.reader.infos
                      if info["min_event_time_ns"] is not None]
            left = min(bounds, default=-(2**63))
        source = self.archive._series_sources(self.source_channel, max(-(2**63), left), self.check,
                                             reader=self.reader, end=right if right is not None and right <= 2**63 - 1 else None)
        try:
            for row in source:
                self.count += 1
                self.report()
                yield row
        finally:
            source.close()

    def raw_native(self, left=None, right=None):
        """Retain every acquisition, including complete duplicate-time groups."""
        cursor = left if left is not None else -(2**63)
        while cursor < 2**63:
            self.check()
            page = self.reader.read(self.source_channel, start=cursor, end=right, limit=1000)
            if not page:
                return
            if len(page) < 1000:
                for row in page:
                    self.count += 1
                    self.report()
                    yield row
                return
            boundary = page[-1]["event_time_ns"]
            if page[0]["event_time_ns"] != boundary:
                for row in page:
                    if row["event_time_ns"] < boundary:
                        self.count += 1
                        self.report()
                        yield row
                cursor = boundary
                continue
            yield from self.exact_group(boundary)
            cursor = boundary + 1

    def exact_group(self, timestamp):
        """Stream a pathological frozen-clock group without growing OFFSETs."""
        for info in self.reader.infos:
            self.check()
            config = self.archive._revision(info["config_digest"])
            stream = config.streams().get(info["stream_key"])
            definition = next((item for item in stream.channels if item.key == self.source_channel), None) if stream else None
            if definition is None:
                continue
            if timestamp is not None and info["sealed"] and (
                    info["min_event_time_ns"] is None or info["min_event_time_ns"] > timestamp or
                    info["max_event_time_ns"] < timestamp):
                continue
            path = storage.safe_path(self.archive.root, info["path"])
            source = storage.iter_segment_samples(self.archive.root, path)
            try:
                for encoded in source:
                    self.check()
                    if encoded["channel_key"] != self.source_channel or encoded["event_time_ns"] != timestamp:
                        continue
                    row = dict(encoded)
                    row.update(segment_uuid=info["segment_uuid"], stream_key=info["stream_key"],
                        config_digest=info["config_digest"], value=storage.decode_value(row),
                        native_value=storage.decode_value(row, "native"), units=definition.units,
                        native_units=definition.calibration.input_units if definition.calibration else definition.units,
                        physical=definition.physical, standard_name=definition.standard_name,
                        native_standard_name=None if definition.calibration else definition.standard_name,
                        calibration_id=definition.calibration.id if definition.calibration else None)
                    for field in ("value_integer", "value_real", "value_text", "value_blob",
                                  "native_integer", "native_real", "native_text", "native_blob"):
                        row.pop(field, None)
                    self.count += 1
                    self.report()
                    yield row
            finally:
                source.close()

    def untimed(self):
        self.check()
        first = self.reader.read(self.source_channel, limit=1)
        if first and first[0]["event_time_ns"] is None:
            yield from self.exact_group(None)

    def convert(self, original):
        row = self.transform(original) if self.transform is not None else self.reader.manual_flags.apply(original, self.channel)
        original = row
        row["source_qc"] = original.get("qc", 2)
        row["source_qc_results"] = original.get("qc_results", {})
        if "original_qc" in row:
            row["original_source_qc"] = row["original_qc"]
            row["original_source_qc_results"] = row.get("original_qc_results", {})
        if not row.get("_virtual"):
            row.update(archive_policy_value=row.get("value"), archive_policy_units=row.get("units"),
                       archive_policy_qc=row.get("qc"))
        if self.use_native:
            row.update(value=row.get("native_value"), units=row.get("native_units"),
                       standard_name=row.get("native_standard_name"), physical=False)
        row["units"] = self.setting.output_units or row.get("units")
        value = row.get("value")
        allowed = row["source_qc"] in self.setting.input_qc_flags and value is not None
        if isinstance(value, Real) and not _finite(value):
            allowed = False
        if allowed and (self.setting.scale != 1 or self.setting.offset != 0):
            try:
                value = calibrate_scalar(value, "affine", [self.setting.scale, self.setting.offset])
            except (ValueError, ArithmeticError):
                allowed = False
        context = {"algorithm": self.setting.smoothing.method, "source_count": 1 if allowed else 0,
                   "source_span_ns": [row["event_time_ns"], row["event_time_ns"]],
                   "source_flag_counts": {str(row["source_qc"]): 1} if allowed else {},
                   "excluded_flag_counts": {} if allowed else {str(row["source_qc"]): 1},
                   "warmup": False, "reset": False}
        if not allowed:
            row.update(value=None, qc=9, _analysis_reason=row.get("_analysis_reason", "source_sample_excluded"))
        else:
            row["value"] = value
        if row.get("transformation"):
            context["transformation"] = row["transformation"]
        row["analysis_context"] = context
        return row

    def manual_boundary(self, before, after):
        return before is not None and after is not None and any(
            _manual_barrier(self.reader.manual_flags, channel, before["event_time_ns"],
                            after["event_time_ns"], self.setting.input_qc_flags)
            for channel in self.review_channels)

    def combine(self, anchor, support, *, method, requested_bounds=None, min_samples=1):
        row = dict(anchor)
        selected = [item for item in support if item.get("value") is not None]
        count = len(selected)
        flags = Counter(str(item["source_qc"]) for item in selected)
        excluded = Counter(str(item["source_qc"]) for item in support if item.get("value") is None)
        context = {"algorithm": method, "source_count": count,
                   "source_span_ns": [selected[0]["event_time_ns"], selected[-1]["event_time_ns"]] if selected else None,
                   "source_flag_counts": dict(flags), "excluded_flag_counts": dict(excluded),
                   "warmup": False, "reset": False}
        if selected:
            context["source_record_endpoints"] = [_identity(selected[0]), _identity(selected[-1])]
            context["source_records_are_endpoints"] = True
        if requested_bounds is not None:
            context["window_bounds_ns"] = list(requested_bounds)
        if anchor.get("transformation"):
            context["transformation"] = anchor["transformation"]
        row["analysis_context"] = context
        row["source_qc"] = _quality(int(flag) for flag in flags)
        if any("manual_flags_revision" in item or "source_manual_flags" in item for item in support):
            row["source_manual_flags"] = _manual_definitions(selected)
            row["original_source_qc"] = _quality(item.get("original_source_qc", item["source_qc"]) for item in selected)
            row["original_source_qc_results"] = [item.get("original_source_qc_results", item.get("source_qc_results", {})) for item in selected]
        reason = None
        if count < min_samples:
            reason = "insufficient_filter_samples"
        elif len({item.get("config_digest") for item in selected}) > 1:
            reason = "configuration_revision_boundary"
        elif self.setting.smoothing.max_gap_seconds is not None and any(
                b["event_time_ns"] - a["event_time_ns"] > seconds_ns(self.setting.smoothing.max_gap_seconds)
                for a, b in zip(selected, selected[1:])):
            reason = "maximum_filter_gap_exceeded"
        if reason:
            row.update(value=None, qc=9, _analysis_reason=reason)
            return row
        values = [item["value"] for item in selected]
        operation = {"mean": lambda: math.fsum(values) / count,
                     "median": lambda: median(values), "min": lambda: min(values), "max": lambda: max(values)}[method]
        value = operation()
        if not _finite(value):
            row.update(value=None, qc=9, _analysis_reason="nonfinite_filter_output")
        else:
            row.update(value=value, qc=row["source_qc"])
        return row

    def window_at(self, original):
        if original is None:
            return None
        identity = original["segment_uuid"], original["sample_id"]
        if identity in self.cache:
            self.cache.move_to_end(identity)
            return self.cache[identity]
        anchor = self.convert(original)
        method = self.setting.smoothing.method
        if method == "none" or anchor["value"] is None:
            result = anchor
        else:
            lo, hi = _window(anchor["event_time_ns"], self.setting.smoothing.window_seconds,
                             self.setting.smoothing.alignment)
            support, run, matching = [], [], None
            previous = None
            maximum = self.setting.smoothing.max_gap_seconds
            old = self.window_buffer_bounds
            if old is None or lo < old[0] or lo > old[1] + 1 or hi < old[1]:
                self.window_buffer.clear()
                read_left = lo
            else:
                while self.window_buffer and self.window_buffer[0]["event_time_ns"] < lo:
                    self.window_buffer.popleft()
                read_left = max(lo, old[1] + 1)
            if read_left <= hi:
                for raw in self.raw(read_left, hi + 1):
                    self.window_buffer.append(raw)
                    if len(self.window_buffer) > 100_000:
                        raise ValueError("A smoothing window exceeds 100,000 source samples; reduce its duration")
            self.window_buffer_bounds = lo, hi
            for raw in self.window_buffer:
                row = self.convert(raw)
                boundary = (row["value"] is None or (previous is not None and (
                    row.get("config_digest") != previous.get("config_digest") or
                    self.manual_boundary(previous, row) or
                    maximum is not None and row["event_time_ns"] - previous["event_time_ns"] > seconds_ns(maximum))))
                if boundary:
                    if any(item["event_time_ns"] == anchor["event_time_ns"] for item in run):
                        matching = run
                        break
                    run = []
                if row["value"] is not None:
                    run.append(row)
                previous = row if row["value"] is not None else None
                if len(run) > 100_000:
                    raise ValueError("A smoothing window exceeds 100,000 source samples; reduce its duration")
            support = matching if matching is not None else run
            # The authoritative anchor cannot disappear at a rejected sample,
            # revision, or configured gap; only its contiguous run participates.
            if not any(item["event_time_ns"] == anchor["event_time_ns"] for item in support):
                support = [anchor]
            result = self.combine(anchor, support, method=method, requested_bounds=(lo, hi),
                                  min_samples=self.setting.smoothing.min_samples)
        self.cache[identity] = result
        if len(self.cache) > 2048:
            self.cache.popitem(last=False)
        return result

    def window_stream(self, left, right):
        setting = self.setting.smoothing
        width = seconds_ns(setting.window_seconds)
        behind = width if setting.alignment == "trailing" else width // 2
        ahead = 0 if setting.alignment == "trailing" else width - behind
        pending, support = deque(), deque()
        previous = None

        def emit(boundary=None):
            while pending and (boundary is None or pending[0]["event_time_ns"] + ahead < boundary):
                anchor = pending.popleft()
                lo, hi = anchor["event_time_ns"] - behind, anchor["event_time_ns"] + ahead
                while support and support[0]["event_time_ns"] < lo:
                    support.popleft()
                rows = [row for row in support if row["event_time_ns"] <= hi]
                if (left is None or anchor["event_time_ns"] >= left) and (right is None or anchor["event_time_ns"] < right):
                    yield self.combine(anchor, rows, method=setting.method, requested_bounds=(lo, hi),
                                       min_samples=setting.min_samples)

        read_left = left - behind if left is not None else None
        read_right = right + ahead if right is not None else None
        for raw in self.raw(read_left, read_right):
            row = self.convert(raw)
            maximum = setting.max_gap_seconds
            boundary = row["value"] is None or (previous is not None and (
                row.get("config_digest") != previous.get("config_digest") or
                self.manual_boundary(previous, row) or
                maximum is not None and row["event_time_ns"] - previous["event_time_ns"] > seconds_ns(maximum)))
            yield from emit(row["event_time_ns"])
            if boundary:
                yield from emit()
                support.clear()
                pending.clear()
            if row["value"] is None:
                if (left is None or row["event_time_ns"] >= left) and (right is None or row["event_time_ns"] < right):
                    yield row
                previous = None
                continue
            support.append(row)
            pending.append(row)
            previous = row
            if len(support) > 100_000:
                raise ValueError("A smoothing window exceeds 100,000 source samples; reduce its duration")
        yield from emit()

    def lowpass(self, left=None, right=None):
        setting = self.setting.smoothing
        tau = setting.time_constant_seconds
        maximum = seconds_ns(setting.max_gap_seconds)
        warmup = seconds_ns(setting.warmup_seconds if setting.warmup_seconds is not None else 5 * tau)
        state, previous, began, run_key, count = None, None, None, None, 0
        flags = Counter()
        original_flags, manual_definitions = Counter(), {}
        # An IIR depends on its entire contiguous run. Start at archive history,
        # never at an arbitrary viewport edge; this is intentionally a warm-up
        # scan until persistent exact checkpoints are available.
        for raw in self.raw(None, right):
            row = self.convert(raw)
            timestamp = row["event_time_ns"]
            reset = (previous is None or row["value"] is None or
                     self.manual_boundary(previous, row) or
                     timestamp - previous["event_time_ns"] > maximum or
                     row.get("config_digest") != previous.get("config_digest"))
            if reset:
                state, began, run_key, count = None, timestamp, _identity(row), 0
                flags.clear()
                original_flags.clear()
                manual_definitions.clear()
            if row["value"] is not None:
                elapsed = (timestamp - previous["event_time_ns"]) / 1e9 if previous is not None and not reset else 0
                alpha = -math.expm1(-elapsed / tau) if elapsed else 1.0
                state = row["value"] if state is None else state + alpha * (row["value"] - state)
                count += 1
                flags[str(row["source_qc"])] += 1
                original_flags[str(row.get("original_source_qc", row["source_qc"]))] += 1
                for flag in _manual_definitions([row]):
                    manual_definitions[flag["id"]] = flag
                if self.reader.manual_flags.has_flags:
                    row["original_source_qc"] = _quality(int(flag) for flag in original_flags)
                    row["source_manual_flags"] = list(manual_definitions.values())
                warming = timestamp - began < warmup or count < setting.min_samples
                quality = _quality(int(flag) for flag in flags)
                row.update(value=None if warming else state, qc=quality, source_qc=quality)
                if warming:
                    row["_analysis_reason"] = "lowpass_warmup"
                context = row["analysis_context"]
                context.update(source_count=count, source_span_ns=[began, timestamp],
                    source_flag_counts=dict(flags), warmup=warming, reset=reset,
                    run_start=run_key, time_constant_seconds=tau, warmup_seconds=warmup / 1e9,
                    source_record_endpoints=[run_key, _identity(row)], source_records_are_endpoints=True)
                if self.reader.manual_flags.has_flags:
                    context["original_source_flag_counts"] = dict(original_flags)
                previous = row
            else:
                previous = None
                row["analysis_context"]["reset"] = True
            self.report("warming_up" if row["analysis_context"]["warmup"] else "filtering")
            if (left is None or timestamp >= left) and (right is None or timestamp < right):
                yield row

    def filtered_range(self, left, right):
        if self.setting.smoothing.method == "lowpass":
            yield from self.lowpass(left, right)
        elif self.setting.smoothing.method in {"mean", "median"}:
            yield from self.window_stream(left, right)
        else:
            for row in self.raw(left, right):
                yield self.convert(row)

    def native(self, left, right):
        if self.setting.smoothing.method == "none":
            for row in self.raw_native(left, right):
                yield self.convert(row)
            return
        filtered = iter(self.filtered_range(left, right))
        current = next(filtered, None)
        try:
            for original in self.raw_native(left, right):
                while current is not None and current["event_time_ns"] < original["event_time_ns"]:
                    current = next(filtered, None)
                own = self.convert(original)
                if own["value"] is None:
                    yield own
                elif current is not None and current["sample_id"] == original["sample_id"] and current["segment_uuid"] == original["segment_uuid"]:
                    yield current
                elif self.setting.smoothing.method in {"mean", "median"}:
                    yield self.window_at(original)
                else:
                    own.update(value=None, qc=9, _analysis_reason="duplicate_not_authoritative_for_temporal_filter")
                    yield own
        finally:
            filtered.close()


def _formula_row(step, anchor, inputs, *, native=False):
    """Evaluate one acquisition and retain the identities of the actual inputs."""
    values = dict(step.constants)
    reason = None
    for port, row in inputs.items():
        raw = native and row is not None and not row.get("_virtual")
        value = row.get("native_value" if raw else "value") if row is not None else None
        units = row.get("native_units" if raw else "units") if row is not None else None
        if not _finite(value):
            reason = f"missing_transformation_input:{port}"
            break
        quantity = row.get("native_standard_name" if raw else "standard_name") if row is not None else None
        try:
            recipes.checked_input(step, port, quantity, units)
        except ValueError as error:
            reason = str(error)
            break
        values[port] = value
    result = None
    if reason is None:
        try:
            result = step.implementation.evaluate(values, step.parameters)
            if not _finite(result):
                reason = "nonfinite_transformation_output"
        except (ValueError, ArithmeticError):
            reason = "transformation_outside_domain"
    contributors = [row for row in inputs.values() if row is not None]
    quality = _quality(row.get("source_qc", row.get("qc", 2)) for row in contributors)
    evidence = {port: {"record": _identity(row), "quality": row.get("source_qc", row.get("qc", 2)),
                       "context": {key: value for key, value in row.get("analysis_context", {}).items()
                                   if key != "transformation"},
                       "upstream_output": row.get("channel_key") if row.get("_virtual") else None}
                for port, row in inputs.items() if row is not None}
    row = {key: anchor.get(key) for key in ("segment_uuid", "record_id", "sample_id", "stream_key",
                                           "config_digest", "event_time_ns", "ingest_time_ns", "receive_time_ns",
                                           "acquisition_time_ns", "acquisition_number")}
    row.update(_virtual=True, channel_key=step.output, value=result if reason is None else None,
               native_value=None, units=step.units, standard_name=step.quantity, physical=True, qc=quality if reason is None else 9,
               qc_results={"transformation_inputs": {port: item["quality"] for port, item in evidence.items()}},
               transformation={"id": step.formula, "version": step.version, "digest": step.implementation.digest,
                               "stage": step.stage, "inputs": evidence})
    if reason:
        row["_analysis_reason"] = reason
    if any("original_qc" in item or "original_source_qc" in item for item in contributors):
        row["original_qc"] = _quality(item.get("original_source_qc", item.get("original_qc", item.get("qc", 2)))
                                     for item in contributors)
        row["source_manual_flags"] = _manual_definitions(contributors)
    return row


class _RecordPlan:
    def __init__(self, archive, profile, reader, check, progress):
        self.archive, self.profile, self.reader = archive, profile, reader
        self.check, self.progress = check, progress
        self.steps, self.anchors = recipes.resolve(archive, profile)

    def physical_inputs(self, key):
        pending, seen, physical = [key], set(), set()
        while pending:
            candidate = pending.pop()
            if candidate not in seen:
                seen.add(candidate)
                step = self.steps.get(candidate)
                if step:
                    pending.extend(step.inputs.values())
                else:
                    physical.add(candidate)
        return tuple(sorted(physical))

    def before_smoothing(self, step, anchor, physical):
        stored = self.reader.record_inputs(anchor, physical)
        memo = {}

        def compute(node):
            if node.output not in memo:
                inputs = {port: compute(self.steps[key]) if key in self.steps else stored.get(key)
                          for port, key in node.inputs.items()}
                memo[node.output] = _formula_row(node, anchor, inputs, native=True)
            return memo[node.output]

        row = compute(step)
        # An upstream pre-smoothing filter applies to the dependent product
        # only after every required transform has been evaluated.
        for key, computed in memo.items():
            bounds = self.steps[key].filter_range
            candidate = computed["value"]
            if bounds and candidate is not None and not bounds[0] <= candidate <= bounds[1]:
                row.update(value=None, qc=9, _analysis_reason=f"transformed_range_filter:{key}")
                break
        return row

    def run(self, key):
        setting = self.profile.channels.get(key, ChannelAnalysis())
        step = self.steps.get(key)
        if step and step.stage == "derived":
            return _DerivedRun(self, step, setting)
        run = _Run(self.archive, key, setting, self.reader, self.check, self.progress)
        run.use_native = key in self.profile.raw_channels
        if step:
            run.source_channel = self.anchors[key]
            run.virtual_definition = recipes.definition(self.archive, self.profile, key)
            run.review_channels = self.physical_inputs(key)
            run.transform = lambda row: self.before_smoothing(step, row, run.review_channels)
        return run


class _DerivedRun(_Run):
    """Merge smoothed inputs by stored record identity, within timestamp groups."""

    def __init__(self, plan, step, setting):
        super().__init__(plan.archive, step.output, setting, plan.reader, plan.check, plan.progress)
        self.plan, self.step = plan, step
        self.source_channel = plan.anchors[step.output]
        self.virtual_definition = recipes.definition(plan.archive, plan.profile, step.output)
        self.review_channels = plan.physical_inputs(step.output)
        pending, processed, frontier = [step], {}, {}
        while pending:
            node = pending.pop()
            if node.output in processed:
                continue
            processed[node.output] = node
            for key in node.inputs.values():
                dependency = plan.steps.get(key)
                if dependency is not None and dependency.stage == "derived":
                    pending.append(dependency)
                else:
                    frontier.setdefault(key, None)
        self.inputs = {key: plan.run(key) for key in frontier}
        self.steps = [node for key, node in plan.steps.items() if key in processed]
        self.driver = next(key for key, run in self.inputs.items()
                           if run.source_channel == self.source_channel)
        self.requires_history = any(run.setting.smoothing.method == "lowpass" for run in self.inputs.values())

    def _derived(self, anchor, inputs):
        values = dict(inputs)
        for step in self.steps:
            row = _formula_row(step, anchor, {port: values.get(key) for port, key in step.inputs.items()})
            setting = self.plan.profile.channels.get(step.output, ChannelAnalysis())
            if row["qc"] not in setting.input_qc_flags and row["value"] is not None:
                row.update(value=None, qc=9, _analysis_reason="source_sample_excluded")
            values[step.output] = row
        result = self.convert(values[self.step.output])
        result["analysis_context"]["input_filter_runs"] = {
            key: item["analysis_context"].get("run_start")
            for key, item in inputs.items()
            if item is not None and self.inputs[key].setting.smoothing.method == "lowpass"
        }
        return result

    def smoothing_boundary(self, before, after):
        previous = before["analysis_context"].get("input_filter_runs", {})
        following = after["analysis_context"].get("input_filter_runs", {})
        if previous != following:
            return "filter_run_boundary"
        gap = after["event_time_ns"] - before["event_time_ns"]
        if any(run.setting.smoothing.method in {"mean", "median"}
               and run.setting.smoothing.max_gap_seconds is not None
               and gap > seconds_ns(run.setting.smoothing.max_gap_seconds) for run in self.inputs.values()):
            return "filter_gap_boundary"
        return None

    def window_at(self, anchor):
        if anchor is None:
            return None
        stored = self.reader.record_inputs(anchor, {run.source_channel for run in self.inputs.values()})
        inputs = {key: run.window_at(stored.get(run.source_channel)) for key, run in self.inputs.items()}
        return self._derived(anchor, inputs)

    def native(self, left, right):
        streams = {key: iter(run.native(left, right)) for key, run in self.inputs.items()}
        try:
            current = {key: next(source, None) for key, source in streams.items()}
            while current[self.driver] is not None:
                timestamp = current[self.driver]["event_time_ns"]
                groups = {}
                group_size = 0
                for key, source in streams.items():
                    row = current[key]
                    while row is not None and row["event_time_ns"] < timestamp:
                        self.check()
                        row = next(source, None)
                    group = {}
                    while row is not None and row["event_time_ns"] == timestamp:
                        self.check()
                        group[row["segment_uuid"], row["record_id"]] = row
                        group_size += 1
                        if group_size > 100_000:
                            raise ValueError("A derived timestamp group exceeds 100,000 acquisitions")
                        row = next(source, None)
                    current[key] = row
                    groups[key] = group
                for identity, anchor in groups[self.driver].items():
                    self.count += 1
                    self.report()
                    yield self._derived(anchor, {key: group.get(identity) for key, group in groups.items()})
        finally:
            for stream in streams.values():
                stream.close()

    def filtered_range(self, left, right):
        per_segment = {}
        timestamp = None
        def winner():
            return max(per_segment.values(), key=lambda row: (
                row["acquisition_time_ns"], row["acquisition_number"], row["segment_uuid"]))
        for row in self.native(left, right):
            if per_segment and timestamp != row["event_time_ns"]:
                yield winner()
                per_segment.clear()
            timestamp = row["event_time_ns"]
            segment = row["segment_uuid"]
            previous = per_segment.get(segment)
            if previous is None or row["acquisition_number"] > previous["acquisition_number"]:
                per_segment[segment] = row
        if per_segment:
            yield winner()

    def untimed(self):
        # Untimed acquisitions cannot have a smoothed value.
        return iter(())


def _contexts(rows):
    return [row["analysis_context"] for row in rows if row is not None]


def iter_analysis(archive, channel: str, *, profile: AnalysisProfile | dict,
                  mode: str, start: int | str | None, end: int | str | None,
                  timestamp: int | str | None = None, step_seconds: float = 1,
                  cancelled: Callable[[], bool] | None = None,
                  progress: Callable[[dict], None] | None = None,
                  include_untimed: bool = False,
                  reader: storage.ObservationReader | None = None) -> Iterator[dict]:
    """Execute analysis in the backend; frontend previews and CSV share it.

    Mean/median smoothing is evaluated at source timestamps before resampling.
    Explicit output aggregation is a sample-weighted alternative to temporal
    interpolation. Smoothing windows include both time endpoints; aggregation
    bins are start-inclusive/end-exclusive to avoid counting boundary samples
    twice in consecutive bins. Source flags and
    derived flags remain separate, and filtering never changes acquisition time.
    """
    profile = validate_profile(archive, profile)
    if reader is not None and reader.root != archive.root:
        raise ValueError("The read context belongs to another archive")
    setting = profile.channels.get(channel, ChannelAnalysis())
    definition = recipes.definition(archive, profile, channel)
    if mode not in {"native", "series", "at", "latest"}:
        raise ValueError("Unknown analysis query mode")
    if setting.aggregation is not None and mode != "series":
        raise ValueError("Output aggregation requires Regular series mode")
    left = parse_ns(start) if start is not None else None
    right = parse_ns(end) if end is not None else None
    instant = parse_ns(timestamp) if timestamp is not None else now_ns()
    if mode == "series" and (left is None or right is None or left >= right):
        raise ValueError("Regular series analysis requires a nonempty start/end range")
    step = seconds_ns(step_seconds)
    if step <= 0:
        raise ValueError("Step must be positive and at least one nanosecond")
    digest = profile_digest(profile)
    recipe_provenance = recipes.provenance(profile)
    processor = QCProcessor()
    flags_definition = definition.model_copy(update={"units": setting.output_units or definition.units,
        "qc": setting.flags or QCConfig(status="not_evaluated")})

    def check():
        if cancelled and cancelled():
            raise QueryCancelledError("Analysis query cancelled")

    def finish(result, sources):
        result = dict(result)
        source_flags = [row.get("source_qc", row.get("qc", 2)) for row in sources if row is not None]
        source_qc = _quality(source_flags)
        derived, tests = processor.evaluate(flags_definition, result.get("value"), result.get("timestamp_ns"))
        combined = _quality([source_qc, derived])
        result.update(channel=channel, display_name=setting.display_name or channel,
            units=setting.output_units or result.get("units", definition.units),
            source_qc=source_qc, source_qc_results=[row.get("source_qc_results", {}) for row in sources if row is not None],
            output_qc=derived, output_qc_results=tests, qc=combined, qc_results=tests,
            analysis_profile_digest=digest, analysis_engine_version=ENGINE_VERSION,
            analysis_context={"stages": recipe_provenance.get("stages") or ["input_eligibility", "units", "temporal_filter", "aggregation" if setting.aggregation else "interpolation", "output_flags"],
                              "sources": _contexts(sources)})
        from .manual_flags import EMPTY_REVISION
        if reader.manual_flags.revision != EMPTY_REVISION:
            result.update(manual_flags_revision=reader.manual_flags.revision,
                source_manual_flags=_manual_definitions([result] + sources),
                original_source_qc=_quality(row.get("original_source_qc", row.get("original_qc", row.get("source_qc", row.get("qc", 2)))) for row in sources if row is not None),
                original_source_qc_results=[row.get("original_source_qc_results", row.get("original_qc_results", row.get("source_qc_results", {}))) for row in sources if row is not None])
            result = reader.manual_flags.apply(result, channel, timefield="timestamp_ns")
            combined = result.get("qc", combined)
        if combined in (3, 4, 9):
            result["usable"] = False
        for name in ("_analysis_reason", "_virtual"):
            result.pop(name, None)
        return result

    with (nullcontext(reader) if reader is not None else storage.ObservationReader(archive.root)) as reader:
        run = (_RecordPlan(archive, profile, reader, check, progress).run(channel) if profile.transformations or profile.raw_channels
               else _Run(archive, channel, setting, reader, check, progress))
        if mode == "native":
            # Start output QC at the beginning of historical observations, so
            # rate/flatline results are independent of the visible viewport.
            source_left = None if setting.flags and (setting.flags.rate_of_change or setting.flags.flatline) else left
            if include_untimed and left is None and right is None:
                for original in run.untimed():
                    row = run.convert(original)
                    if (not profile.transformations and not run.use_native) or setting.smoothing.method != "none":
                        row.update(value=None, qc=9, _analysis_reason="untimed_source_cannot_be_temporally_processed")
                    available = row.get("value") is not None
                    point = {**row, "timestamp_ns": None, "method": "native",
                             "status": "observed" if available else "unavailable",
                             "usable": available, "reason": row.get("_analysis_reason"),
                             "source_timestamps_ns": [], "source_records": [_identity(row)]}
                    yield finish(point, [row])
            for row in run.native(source_left, right):
                check()
                point = {**row, "timestamp_ns": row["event_time_ns"], "method": "filtered" if setting.smoothing.method != "none" else "native",
                         "status": "observed" if row["value"] is not None else "unavailable",
                         "usable": row["value"] is not None, "reason": row.get("_analysis_reason"),
                         "source_timestamps_ns": [row["event_time_ns"]], "source_records": [_identity(row)]}
                result = finish(point, [row])
                if left is None or row["event_time_ns"] >= left:
                    yield result
            run.report(force=True)
            return
        targets = range(left, right, step) if mode == "series" else [instant]
        # Output temporal tests need prior targets on the same grid, rather than
        # arbitrary history from a previous viewport or a frontend cache.
        halo = 0
        if mode == "series" and setting.flags:
            halo = max(1 if setting.flags.rate_of_change else 0,
                       setting.flags.flatline.window - 1 if setting.flags.flatline else 0)
            halo = min(halo, (left + 2**63) // step)
            targets = range(left - halo * step, right, step)
        lowpass_source, low_before, low_after = None, None, None
        aggregate_source, aggregate_after, aggregate_window = None, None, deque()
        if setting.aggregation:
            aggregation = setting.aggregation
            first = targets.start
            lo, _ = _window(first, aggregation.window_seconds, aggregation.alignment)
            _, hi = _window(right - 1, aggregation.window_seconds, aggregation.alignment)
            aggregate_source = iter(run.filtered_range(lo, hi))
            aggregate_after = next(aggregate_source, None)
        elif setting.smoothing.method == "lowpass":
            lowpass_source = iter(run.lowpass())
            low_after = next(lowpass_source, None)
        elif isinstance(run, _DerivedRun) and run.requires_history:
            first = targets.start if isinstance(targets, range) else targets[0]
            lower, _ = reader.neighbors(run.source_channel, first)
            upper_target = targets[-1]
            _, upper = reader.neighbors(run.source_channel, upper_target)
            source_end = upper["event_time_ns"] + 1 if upper else None
            lowpass_source = iter(run.filtered_range(lower["event_time_ns"] if lower else first, source_end))
            low_after = next(lowpass_source, None)
        elif mode == "series":
            streams = {stream.key for config in reader.configurations for stream in config.streams().values()
                       if any(item.key == run.source_channel for item in stream.channels)}
            source_rows = sum(info["record_count"] for info in reader.candidates(None, left, right, "event")
                              if info["stream_key"] in streams)
            if ((right - targets.start + step - 1) // step) * 8 >= source_rows:
                raw_before, _ = reader.neighbors(run.source_channel, targets.start)
                low_before = run.window_at(raw_before)
                lowpass_source = iter(run.filtered_range(targets.start + 1, None))
                low_after = next(lowpass_source, None)
        try:
            for target in targets:
                check()
                if setting.aggregation:
                    lo, hi = _window(target, aggregation.window_seconds, aggregation.alignment)
                    while aggregate_after is not None and aggregate_after["event_time_ns"] < hi:
                        aggregate_window.append(aggregate_after)
                        if len(aggregate_window) > 100_000:
                            raise ValueError("An aggregation window exceeds 100,000 source samples; reduce its duration")
                        aggregate_after = next(aggregate_source, None)
                    while aggregate_window and aggregate_window[0]["event_time_ns"] < lo:
                        aggregate_window.popleft()
                    sources = list(aggregate_window)
                    anchor = sources[-1] if sources else {"event_time_ns": target, "units": setting.output_units or definition.units,
                        "source_qc": 2, "source_qc_results": {}, "analysis_context": {}}
                    aggregated = run.combine(anchor, sources, method=aggregation.method,
                                             requested_bounds=(lo, hi), min_samples=aggregation.min_samples)
                    point = {"timestamp_ns": target, "value": aggregated["value"], "units": aggregated.get("units"),
                        "method": "aggregate_" + aggregation.method,
                        "status": "aggregated" if aggregated["value"] is not None else "unavailable",
                        "usable": aggregated["value"] is not None, "reason": aggregated.get("_analysis_reason"),
                        "source_timestamps_ns": [sources[0]["event_time_ns"], sources[-1]["event_time_ns"]] if sources else [],
                        "source_records": [_identity(sources[0]), _identity(sources[-1])] if sources else []}
                    # Complete contributor bounds/counts describe the operation;
                    # endpoints are explicitly not an exhaustive sample list.
                    result = finish(point, [aggregated])
                    result["analysis_context"]["source_records_are_endpoints"] = True
                else:
                    if lowpass_source is not None:
                        while low_after is not None and low_after["event_time_ns"] <= target:
                            low_before, low_after = low_after, next(lowpass_source, None)
                        before, after = low_before, low_after
                    else:
                        raw_before, raw_after = reader.neighbors(run.source_channel, target)
                        run.count += int(raw_before is not None) + int(raw_after is not None)
                        run.report()
                        before, after = run.window_at(raw_before), run.window_at(raw_after)
                    anchor = before or after
                    policy = run.policy(anchor)
                    interpolation = setting.interpolation or policy.interpolation
                    point = evaluate(channel, target, interpolation, before, after,
                                     units=setting.output_units or (anchor.get("units") if anchor else policy.units), latest=mode == "latest")
                    sources = [row for row in (before, after) if row is not None and (
                        row["event_time_ns"] in point.get("source_timestamps_ns", []) or not point.get("source_timestamps_ns"))]
                    barriers = [flag for row in sources for source_channel in run.review_channels
                                for flag in _manual_barriers(reader.manual_flags, source_channel, row["event_time_ns"],
                                                             target, interpolation.allowed_qc_flags)]
                    if barriers:
                        point.update(value=None, status="unavailable", usable=False,
                                     reason="manual_flag_boundary", data_gap=True, qc=9,
                                     source_manual_flags=_manual_definitions([{"source_manual_flags": barriers}]))
                    # Filtering never creates permission to interpolate across
                    # an explicit IIR reset, even if an interpolation tolerance
                    # happens to be larger than the filter's gap threshold.
                    if before and after and setting.smoothing.method == "lowpass" and (
                            before["analysis_context"].get("run_start") != after["analysis_context"].get("run_start")) and target != before["event_time_ns"]:
                        point.update(value=None, status="unavailable", usable=False,
                                     reason="filter_run_boundary", data_gap=True)
                    if before and after and setting.smoothing.method in {"mean", "median"} and setting.smoothing.max_gap_seconds is not None and (
                            after["event_time_ns"] - before["event_time_ns"] > seconds_ns(setting.smoothing.max_gap_seconds)) and target != before["event_time_ns"]:
                        point.update(value=None, status="unavailable", usable=False,
                                     reason="filter_gap_boundary", data_gap=True)
                    if (before and after and isinstance(run, _DerivedRun)
                            and point["status"] == "interpolated"):
                        reason = run.smoothing_boundary(before, after)
                        if reason:
                            point.update(value=None, status="unavailable", usable=False,
                                         reason=reason, data_gap=True, qc=9)
                    if point.get("value") is None:
                        reason = next((row.get("_analysis_reason") for row in sources if row.get("_analysis_reason")), None)
                        if reason:
                            point["reason"] = reason
                    result = finish(point, sources)
                if mode != "series" or target >= left:
                    yield result
            run.report(force=True)
        finally:
            for source in (lowpass_source, aggregate_source):
                if source is not None:
                    source.close()

