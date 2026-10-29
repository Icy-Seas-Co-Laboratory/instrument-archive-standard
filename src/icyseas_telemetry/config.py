"""Strict, inspectable TOML metadata for TAS 0.1 archives.

Coefficients are data, never executable expressions. All keys are portable path
components because stream keys also name directories in an archive.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import struct
import tomllib
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NUMERIC_TYPES = {"float64", "float32", "int64", "int32", "int16", "int8", "uint64", "uint32", "uint16", "uint8"}
VALUE_TYPES = NUMERIC_TYPES | {"text"} | {f"{item}_array" for item in NUMERIC_TYPES}
STRUCT_TYPES = {"float64": "d", "float32": "f", "int64": "q", "int32": "i", "int16": "h", "int8": "b", "uint64": "Q", "uint32": "I", "uint16": "H", "uint8": "B"}
NMEA_TYPES = {
    **{name: "float64" for name in ("latitude", "longitude", "speed_knots", "course", "altitude", "hdop")},
    **{name: "int32" for name in ("fix_quality", "satellites")},
    **{name: "text" for name in ("status", "sentence_type", "time", "date", "talker", "altitude_units")},
    "fix_valid": "bool",
}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True, allow_inf_nan=False)


def _key(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value) or ".." in value:
        raise ValueError("keys must be portable names with letters, digits, dots, underscores or hyphens")
    return value


class ArchiveMetadata(Model):
    format: Literal["icyseas-tas"] = "icyseas-tas"
    version: Literal["0.1.0", "0.2.0"] = "0.1.0"
    deployment_uuid: UUID
    deployment_name: str = Field(min_length=1)
    platform_name: str = Field(min_length=1)
    time_reference: Literal["UTC"] = "UTC"
    description: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class BinaryFieldConfig(Model):
    name: str = Field(min_length=1)
    offset: int = Field(ge=0)
    type: str
    count: int = Field(default=1, ge=1, le=1_000_000)

    @field_validator("type")
    @classmethod
    def known_type(cls, value: str) -> str:
        if value not in NUMERIC_TYPES:
            raise ValueError(f"unsupported binary field type: {value}")
        return value


class ParserConfig(Model):
    type: Literal["csv", "jsonl", "binary", "nmea"]
    delimiter: str = ","
    fieldnames: list[str] = Field(default_factory=list)
    has_header: bool = True
    types: dict[str, str] = Field(default_factory=dict)
    missing_values: list[str] = Field(default_factory=lambda: ["", "NA", "NaN"])
    timestamp_field: str | None = None
    timestamp_unit: Literal["s", "ms", "us", "ns"] | None = None
    timestamp_format: Literal["iso8601", "labview"] = "iso8601"
    timestamp_utc_offset_seconds: int | None = Field(default=None, ge=-86400, le=86400)
    integrity_equal_fields: tuple[str, str] | None = None
    sequence_field: str | None = None
    record_length: int | None = Field(default=None, ge=1, le=128 * 1024 * 1024)
    endian: Literal["little", "big"] = "little"
    fields: list[BinaryFieldConfig] = Field(default_factory=list)
    paths: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_parser(self) -> "ParserConfig":
        if len(self.delimiter) != 1 or self.delimiter in "\r\n":
            raise ValueError("CSV delimiter must be one non-newline character")
        if len(self.fieldnames) != len(set(self.fieldnames)):
            raise ValueError("duplicate parser field names")
        for value in self.types.values():
            if value not in VALUE_TYPES:
                raise ValueError(f"unsupported parser value type: {value}")
        if self.type == "csv" and not self.fieldnames:
            raise ValueError("CSV requires explicit fieldnames for reproducible parser restarts")
        if self.type == "csv":
            for name in [self.timestamp_field, self.sequence_field, *self.types, *(self.integrity_equal_fields or ())]:
                if name is not None and name not in self.fieldnames:
                    raise ValueError(f"CSV field reference is not declared in fieldnames: {name}")
        if self.timestamp_format == "labview" and (self.timestamp_field is None or self.timestamp_unit is not None):
            raise ValueError("LabVIEW timestamps require timestamp_field and do not use Unix timestamp_unit")
        if self.timestamp_utc_offset_seconds is not None and self.timestamp_format != "labview":
            raise ValueError("timestamp_utc_offset_seconds requires labview timestamp_format")
        if self.integrity_equal_fields and len(set(self.integrity_equal_fields)) != 2:
            raise ValueError("integrity_equal_fields must identify two distinct fields")
        if self.type == "binary":
            if self.record_length is None or not self.fields:
                raise ValueError("binary parser requires record_length and fields")
            if len({f.name for f in self.fields}) != len(self.fields):
                raise ValueError("duplicate binary field names")
            ranges = []
            for item in self.fields:
                end = item.offset + struct.calcsize(STRUCT_TYPES[item.type]) * item.count
                if end > self.record_length:
                    raise ValueError(f"binary field {item.name} extends beyond record_length")
                if any(item.offset < other_end and end > other_start for other_start, other_end in ranges):
                    raise ValueError(f"overlapping binary field: {item.name}")
                ranges.append((item.offset, end))
        elif self.fields or self.record_length is not None:
            raise ValueError("binary fields and record_length require a binary parser")
        if self.paths and self.type != "jsonl":
            raise ValueError("field paths require a jsonl parser")
        if any(not path or any(not part for part in path.split(".")) for path in self.paths.values()):
            raise ValueError("JSON paths must contain nonempty dot-separated names")
        return self


class CalibrationConfig(Model):
    id: str = Field(min_length=1)
    device_uuid: UUID
    channel_key: str
    method: Literal["identity", "affine", "polynomial"]
    coefficients: list[float] = Field(default_factory=list)
    input_units: str = Field(min_length=1)
    output_units: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    valid_from: int | str | None = None
    valid_until: int | str | None = None

    @model_validator(mode="after")
    def valid_coefficients(self) -> "CalibrationConfig":
        if self.method == "identity" and self.coefficients:
            raise ValueError("identity calibration has no coefficients")
        if self.method == "affine" and len(self.coefficients) != 2:
            raise ValueError("affine coefficients must be [a, b] for y = a*x + b")
        if self.method == "polynomial" and not self.coefficients:
            raise ValueError("polynomial requires coefficients in constant-term-first order")
        from .timeutil import parse_ns
        start = parse_ns(self.valid_from) if self.valid_from is not None else None
        stop = parse_ns(self.valid_until) if self.valid_until is not None else None
        if start is not None and stop is not None and start >= stop:
            raise ValueError("calibration validity requires valid_from < valid_until")
        return self


class GrossRangeConfig(Model):
    suspect: tuple[float, float] | None = None
    fail: tuple[float, float]

    @model_validator(mode="after")
    def valid_bounds(self) -> "GrossRangeConfig":
        if self.fail[0] > self.fail[1]:
            raise ValueError("gross-range fail minimum exceeds maximum")
        if self.suspect is not None:
            if not self.fail[0] <= self.suspect[0] <= self.suspect[1] <= self.fail[1]:
                raise ValueError("gross-range suspect bounds must lie within fail bounds")
        return self


class RateOfChangeConfig(Model):
    suspect: float | None = Field(default=None, ge=0)
    fail: float = Field(ge=0)

    @model_validator(mode="after")
    def valid_bounds(self) -> "RateOfChangeConfig":
        if self.suspect is not None and self.suspect > self.fail:
            raise ValueError("rate suspect threshold exceeds fail threshold")
        return self


class FlatlineConfig(Model):
    window: int = Field(ge=2, le=1_000_000)
    tolerance: float = Field(default=0, ge=0)
    flag: Literal[3, 4] = 4


class QCConfig(Model):
    status: Literal["configured", "not_evaluated"] = "configured"
    gross_range: GrossRangeConfig | None = None
    rate_of_change: RateOfChangeConfig | None = None
    flatline: FlatlineConfig | None = None


class InterpolationConfig(Model):
    method: Literal["none", "linear", "circular_linear", "nearest", "previous"] = "none"
    max_gap_seconds: float | None = Field(default=None, gt=0)
    max_distance_seconds: float | None = Field(default=None, ge=0)
    max_age_seconds: float | None = Field(default=None, ge=0)
    allowed_qc_flags: list[Literal[1, 2, 3, 4, 9]] = Field(default_factory=lambda: [1, 2])
    period: float = Field(default=360, gt=0)

    @model_validator(mode="after")
    def valid_rules(self) -> "InterpolationConfig":
        required = {"linear": "max_gap_seconds", "circular_linear": "max_gap_seconds", "nearest": "max_distance_seconds", "previous": "max_age_seconds"}
        if self.method in required and getattr(self, required[self.method]) is None:
            raise ValueError(f"{self.method} requires {required[self.method]}")
        if not self.allowed_qc_flags or len(set(self.allowed_qc_flags)) != len(self.allowed_qc_flags):
            raise ValueError("allowed_qc_flags must be nonempty and unique")
        return self


class Channel(Model):
    key: str
    input_field: str = Field(min_length=1)
    value_type: str
    units: str | None = Field(default=None, min_length=1)
    standard_name: str | None = None
    physical: bool = False
    description: str | None = None
    calibration: CalibrationConfig | None = None
    qc: QCConfig = Field(default_factory=QCConfig)
    interpolation: InterpolationConfig = Field(default_factory=InterpolationConfig)
    metadata: dict[str, Any] = Field(default_factory=dict)

    _valid_key = field_validator("key")(_key)

    @model_validator(mode="after")
    def valid_channel(self) -> "Channel":
        if self.value_type not in VALUE_TYPES:
            raise ValueError(f"unsupported channel value_type: {self.value_type}")
        scalar_numeric = self.value_type in NUMERIC_TYPES
        if not scalar_numeric and self.interpolation.method in {"linear", "circular_linear"}:
            raise ValueError("linear interpolation requires a scalar numeric channel")
        if not scalar_numeric and (self.qc.gross_range or self.qc.rate_of_change or self.qc.flatline):
            raise ValueError("numeric QC tests require a scalar numeric channel")
        if self.value_type == "text" and self.calibration:
            raise ValueError("text channels cannot be calibrated")
        if self.calibration and self.calibration.output_units != self.units:
            raise ValueError("channel units must equal calibration output_units")
        if self.calibration and self.calibration.channel_key != self.key:
            raise ValueError("calibration channel binding does not match channel key")
        if self.calibration and self.calibration.method != "identity":
            expected = "float64_array" if self.value_type.endswith("_array") else "float64"
            if self.value_type != expected:
                raise ValueError(f"nonidentity calibration requires value_type {expected}")
        return self


class Stream(Model):
    key: str
    uuid: UUID
    nominal_rate_hz: float | None = Field(default=None, gt=0)
    parser: ParserConfig
    clock_id: str = Field(min_length=1)
    timestamp_basis: Literal["device", "GPS", "gps", "acquisition", "reception", "reconstructed", "unknown"]
    timestamp_uncertainty_ns: int | None = Field(default=None, ge=0, le=2**63 - 1)
    channels: list[Channel] = Field(min_length=1)
    description: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    _valid_key = field_validator("key")(_key)

    @model_validator(mode="after")
    def valid_references(self) -> "Stream":
        declared = set(self.parser.fieldnames) | set(self.parser.types) | set(self.parser.paths) | {item.name for item in self.parser.fields}
        if self.parser.type == "nmea":
            declared |= set(NMEA_TYPES)
        if declared:
            for channel in self.channels:
                if channel.input_field not in declared:
                    raise ValueError(f"channel {channel.key} input_field is not declared by parser")
        for channel in self.channels:
            if self.parser.type in {"csv", "jsonl"}:
                source_type = self.parser.types.get(channel.input_field)
                if channel.value_type != "text" and (source_type is None or source_type == "text"):
                    raise ValueError(f"numeric channel {channel.key} requires an explicit numeric parser type")
                source_type = source_type or "text"
            elif self.parser.type == "binary":
                source = next(item for item in self.parser.fields if item.name == channel.input_field)
                source_type = source.type + ("_array" if source.count > 1 else "")
            else:
                source_type = self.parser.types.get(channel.input_field, NMEA_TYPES.get(channel.input_field))
                if source_type is None:
                    raise ValueError(f"unknown NMEA native field: {channel.input_field}")
            if source_type is not None:
                if source_type.endswith("_array") != channel.value_type.endswith("_array"):
                    raise ValueError(f"native and output array shapes differ for {channel.key}")
                if (source_type == "text") != (channel.value_type == "text"):
                    raise ValueError(f"native and output numeric/text types differ for {channel.key}")
                if channel.calibration is None or channel.calibration.method == "identity":
                    if source_type != channel.value_type:
                        raise ValueError(f"native and output value types must match without a nonidentity calibration for {channel.key}")
                elif source_type.removesuffix("_array") not in NUMERIC_TYPES:
                    raise ValueError(f"calibration requires a numeric native value for {channel.key}")
        return self


class Instrument(Model):
    key: str
    device_uuid: UUID
    installation_uuid: UUID
    manufacturer: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)
    serial_number: str | None = None
    role: str = Field(min_length=1)
    description: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    streams: list[Stream] = Field(min_length=1)

    _valid_key = field_validator("key")(_key)


class Config(Model):
    archive: ArchiveMetadata
    instruments: list[Instrument] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_and_bound(self) -> "Config":
        keys: set[str] = set()
        uuids: set[UUID] = {self.archive.deployment_uuid}
        for instrument in self.instruments:
            for key in [instrument.key, *(stream.key for stream in instrument.streams), *(channel.key for stream in instrument.streams for channel in stream.channels)]:
                if key in keys:
                    raise ValueError(f"duplicate key: {key}")
                keys.add(key)
            for identity in [instrument.device_uuid, instrument.installation_uuid, *(stream.uuid for stream in instrument.streams)]:
                if identity in uuids:
                    raise ValueError(f"duplicate UUID: {identity}")
                uuids.add(identity)
            for stream in instrument.streams:
                if not stream.key.startswith(instrument.key + "."):
                    raise ValueError("stream key must be qualified by its instrument key")
                for channel in stream.channels:
                    if self.archive.version == '0.2.0' and (channel.qc.rate_of_change or channel.qc.flatline):
                        raise ValueError('TAS 0.2 QC is sample-local; temporal rate/flatline checks are outside scope')
                    if not channel.key.startswith(instrument.key + "."):
                        raise ValueError("channel key must be qualified by its instrument key")
                    if channel.calibration and channel.calibration.device_uuid != instrument.device_uuid:
                        raise ValueError(f"calibration device binding does not match instrument for {channel.key}")
        return self

    def streams(self) -> dict[str, Stream]:
        return {stream.key: stream for instrument in self.instruments for stream in instrument.streams}

    def channels(self) -> dict[str, Channel]:
        return {channel.key: channel for stream in self.streams().values() for channel in stream.channels}

    def instrument_for_stream(self, key: str) -> Instrument:
        for instrument in self.instruments:
            if any(stream.key == key for stream in instrument.streams):
                return instrument
        raise KeyError(f"unknown stream: {key}")


def load_config(path: str | Path) -> Config:
    return parse_config(Path(path).read_bytes())


def parse_config(data: bytes) -> Config:
    """Validate the exact bytes that will be hashed and preserved as a revision."""
    return Config.model_validate(tomllib.loads(data.decode("utf-8")))


def configuration_digest(data: bytes) -> str:
    """Hash exact source bytes, including comments and whitespace."""
    return hashlib.sha256(data).hexdigest()
