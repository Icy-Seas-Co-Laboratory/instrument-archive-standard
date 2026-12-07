"""Bounded source inspection and conservative configuration drafts for Explorer.

Inference is advisory schema discovery. Actual parsing and configuration
validation use IAS, and no clock epoch, units, calibration or QC is guessed.
"""
from __future__ import annotations

import csv
from hashlib import sha256
from decimal import Decimal
import io
import itertools
import json
import math
import os
from pathlib import Path
import re
from typing import Annotated, Any, Callable, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import parse_config
from .parsers import iter_csv_records, make_parser
from .timeutil import parse_ns

MAX_SAMPLE_BYTES = 256 * 1024
MAX_SAMPLE_RECORDS = 100
MAX_INPUT_FILES = 1000
MAX_STREAMS = 128
# Kept as a compatibility name for callers; input files and streams have separate bounds.
MAX_SOURCES = MAX_INPUT_FILES
MAX_FIELDS = 128
MAX_DEPTH = 8
MAX_CONFIG_BYTES = 512 * 1024
MISSING = {"", "NA", "NaN"}
VALUE_TYPE = Literal["int64", "uint64", "float64", "text"]
NOTICE = "Suggestions use bounded samples. Review headers, field types and clock interpretation before saving."
POLICY_NOTICE = "Units and calibration remain unknown unless provided. QC is not evaluated; interpolation is disabled; provisional instrument identities do not identify verified hardware. Default missing tokens (empty, NA, NaN) apply to every field, including text; review this policy."


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[Annotated[str, Field(min_length=1, max_length=1024)]] = Field(min_length=1, max_length=MAX_SOURCES)


class DraftField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=256)
    value_type: VALUE_TYPE = "text"
    units: str | None = Field(default=None, min_length=1, max_length=128)
    included: bool = True
    examples: list[str] = Field(default_factory=list, max_length=3)
    evidence: str = Field(default="Operator supplied", max_length=1024)
    path: str | None = Field(default=None, max_length=1024)

    @field_validator("units", mode="before")
    @classmethod
    def empty_units_unknown(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("examples")
    @classmethod
    def bounded_examples(cls, values):
        if any(len(value) > 200 for value in values):
            raise ValueError("Examples must be at most 200 characters")
        return values


class SourceOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)
    has_header: bool | None = None
    skip_blank_lines: bool = False


class DraftStream(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=1024)
    sources: list[Annotated[str, Field(min_length=1, max_length=1024)]] = Field(default_factory=list, max_length=MAX_INPUT_FILES)
    source_options: list[SourceOption] = Field(default_factory=list, max_length=MAX_INPUT_FILES)
    group_label: str | None = Field(default=None, max_length=1024)
    source_count: int | None = Field(default=None, ge=1, le=MAX_INPUT_FILES)
    sampled_source_count: int | None = Field(default=None, ge=1, le=MAX_INPUT_FILES)
    instrument_key: str = Field(min_length=1, max_length=128)
    stream_key: str = Field(min_length=1, max_length=256)
    parser_type: Literal["csv", "jsonl", "unsupported"]
    delimiter: str = Field(default=",", min_length=1, max_length=1)
    has_header: bool = True
    missing_values: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=lambda: ["", "NA", "NaN"], max_length=32)
    fields: list[DraftField] = Field(default_factory=list, max_length=MAX_FIELDS)
    timestamp_field: str | None = Field(default=None, max_length=256)
    timestamp_format: Literal["iso8601", "unix", "labview", "none"] = "none"
    timestamp_unit: Literal["s", "ms", "us", "ns"] | None = None
    timestamp_basis: Literal["unknown", "device", "GPS", "gps", "acquisition", "reception", "reconstructed"] = "unknown"
    timestamp_utc_offset_seconds: int | None = Field(default=None, ge=-86400, le=86400)
    sample_count: int = Field(default=0, ge=0, le=MAX_SAMPLE_RECORDS * MAX_INPUT_FILES)
    warnings: list[str] = Field(default_factory=list, max_length=100)
    manufacturer: str | None = Field(default=None, min_length=1, max_length=256)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    serial_number: str | None = Field(default=None, max_length=256)
    role: str = Field(default="unclassified", min_length=1, max_length=256)

    @field_validator("manufacturer", "model", "serial_number", mode="before")
    @classmethod
    def empty_metadata_unknown(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("role", mode="before")
    @classmethod
    def blank_role_unclassified(cls, value):
        return "unclassified" if isinstance(value, str) and not value.strip() else value

    @field_validator("warnings")
    @classmethod
    def bounded_warnings(cls, values):
        if any(len(value) > 2048 for value in values):
            raise ValueError("Warnings exceed the size limit")
        return values


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deployment_name: str = Field(min_length=1, max_length=256)
    platform_name: str = Field(default="Unknown platform", min_length=1, max_length=256)
    filename: str = Field(default="instruments.toml", min_length=1, max_length=128)
    streams: list[DraftStream] = Field(min_length=1, max_length=MAX_STREAMS)


class Mapping(SourceOption):
    stream: str = Field(min_length=1, max_length=256)


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(default="instruments.toml", min_length=1, max_length=128)
    toml: str = Field(min_length=1, max_length=MAX_CONFIG_BYTES)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    sources: list[Mapping] = Field(min_length=1, max_length=MAX_SOURCES)


def _filename(value: str) -> str:
    if ".." in value or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.toml", value):
        raise ValueError("Configuration filename must be a simple .toml filename within the import root")
    return value


def _sample(path: Path) -> tuple[bytes, bool]:
    with path.open("rb") as file:
        data = file.read(MAX_SAMPLE_BYTES + 1)
    truncated = len(data) > MAX_SAMPLE_BYTES
    data = data[:MAX_SAMPLE_BYTES]
    if truncated:
        # A partial final physical line cannot be used as evidence. CSV's
        # logical-record framing below also removes an unfinished quoted row.
        last_newline = data.rfind(b"\n")
        data = data[:last_newline + 1] if last_newline >= 0 else b""
    return data, truncated


def _payloads(path: Path, kind: str, delimiter: str = ",") -> tuple[list[bytes], list[str]]:
    data, truncated = _sample(path)
    warnings = []
    if truncated:
        warnings.append(f"Sample limited to {MAX_SAMPLE_BYTES} bytes; incomplete trailing records were excluded.")
    iterator = iter_csv_records(io.BytesIO(data), delimiter) if kind == "csv" else iter(data.splitlines(keepends=True))
    records = list(itertools.islice(iterator, MAX_SAMPLE_RECORDS + (1 if kind == "csv" else 0) + 1))
    if truncated and kind == "csv" and records:
        try:
            list(csv.reader(io.StringIO(records[-1].decode("utf-8-sig")), delimiter=delimiter, strict=True))
        except (csv.Error, UnicodeError):
            records.pop()
    limit = MAX_SAMPLE_RECORDS + (1 if kind == "csv" else 0)
    if len(records) > limit:
        warnings.append(f"Sample limited to {MAX_SAMPLE_RECORDS} data records.")
    return records[:limit], warnings


def _iso(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parse_ns(value)
    except (ValueError, TypeError, OverflowError):
        return False
    return True


def _inferred_type(values: list[Any]) -> tuple[str, str]:
    present = [value for value in values if value is not None and not (isinstance(value, str) and value in MISSING)]
    if not present:
        return "text", "No nonmissing values in the sample; retained as text."
    if any(isinstance(value, (bool, list, dict)) for value in present):
        return "text", "Boolean or structured values retained as text; no numeric meaning assumed."
    if any(isinstance(value, str) and re.fullmatch(r"[+-]?0\d+(?:\.\d*)?(?:[Ee][+-]?\d+)?", value.strip()) for value in present):
        return "text", "Significant leading zeros may identify codes or serial numbers; retained as text."
    for value in present:
        if isinstance(value, Decimal):
            try:
                if not value.is_finite() or Decimal(str(float(value))) != value:
                    return "text", "Source decimal precision exceeds binary64; the IAS parser must be checked before this field can be safely selected."
            except (ValueError, OverflowError):
                return "text", "Source decimal exceeds binary64 bounds; explicit parser review is required."
    integers = []
    for value in present:
        if isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip())):
            integers.append(int(value))
        else:
            break
    if len(integers) == len(present):
        low, high = min(integers), max(integers)
        if -(2**63) <= low and high <= 2**63 - 1:
            detail = " Binary64 exact range verified." if max(abs(low), abs(high)) <= 2**53 else " Values require integer precision beyond binary64."
            return "int64", "Every nonmissing sampled value is an exact signed 64-bit integer." + detail
        if low >= 0 and high <= 2**64 - 1:
            return "uint64", "Every nonmissing sampled value is an exact unsigned 64-bit integer. Values require integer precision beyond binary64."
        return "text", "Integer values exceed IAS 64-bit storage bounds; retained as text."
    numbers = []
    for value in present:
        try:
            if isinstance(value, str) and not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?", value.strip()):
                raise ValueError("Not a decimal number")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("Not finite")
            if (isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()))) and (abs(int(value)) > 2**53 or int(number) != int(value)):
                return "text", "Mixed numeric values include integers that binary64 cannot preserve; retained as text."
            numbers.append(number)
        except (ValueError, TypeError, OverflowError):
            return "text", "Text or mixed numeric/text evidence; retained as text subject to the reviewed missing-token policy."
    return "float64", "Every nonmissing sampled value is a finite decimal number; review binary64 precision."


def _example(value: Any) -> str:
    text = str(value) if isinstance(value, (str, Decimal)) else json.dumps(value, ensure_ascii=False, allow_nan=False, default=str)
    return text[:157] + "..." if len(text) > 160 else text


def _flatten(value: dict, prefix: str = "", depth: int = 0) -> dict[str, Any]:
    if depth > MAX_DEPTH:
        raise ValueError(f"JSON nesting exceeds the {MAX_DEPTH}-level inspection limit")
    result = {}
    for name, item in value.items():
        if not name or "." in name or len(name) > 256:
            raise ValueError("JSON keys containing dots, empty names or overly long names need an explicit parser schema")
        path = f"{prefix}.{name}" if prefix else name
        if len(path) > 256:
            raise ValueError("JSON paths exceed the field-name inspection limit")
        if isinstance(item, dict):
            result.update(_flatten(item, path, depth + 1))
        else:
            result[path] = item
        if len(result) > MAX_FIELDS:
            raise ValueError(f"Source exceeds the {MAX_FIELDS}-field inspection limit")
    return result


def _json(payload: bytes) -> dict:
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"Duplicate JSON key: {key[:256]}")
            obj[key] = value
        return obj
    def reject(value):
        raise ValueError(f"Nonstandard JSON number: {value}")
    value = json.loads(payload, object_pairs_hook=unique, parse_constant=reject, parse_float=Decimal)
    if not isinstance(value, dict):
        raise ValueError("JSONL records must be objects")
    return value


def _probe_one(path: Path, source: str, index: int) -> dict:
    stream: dict[str, Any] = {"source": source, "instrument_key": f"instrument_{index}",
        "stream_key": f"instrument_{index}.records", "parser_type": "unsupported", "delimiter": ",", "has_header": False, "missing_values": ["", "NA", "NaN"],
        "fields": [], "timestamp_field": None, "timestamp_format": "none", "timestamp_unit": None,
        "timestamp_basis": "unknown", "timestamp_utc_offset_seconds": None, "sample_count": 0, "warnings": []}
    data, truncated = _sample(path)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        stream["warnings"].append("Binary or non-UTF-8 source requires an explicit parser schema; automatic configuration is unsupported.")
        return stream
    if not text.strip():
        stream["warnings"].append("No complete nonempty records were available in the bounded sample.")
        return stream
    if path.suffix.lower() in {".bin", ".raw"} or any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        stream["warnings"].append("Binary source requires an explicit record layout; it cannot be safely inferred as CSV.")
        return stream
    if text.lstrip().startswith("$") or path.suffix.lower() in {".nmea", ".nme"}:
        stream["warnings"].append("NMEA needs an explicitly reviewed built-in RMC/GGA configuration; the configuration wizard does not infer it.")
        return stream
    kind = "jsonl" if text.lstrip().startswith("{") or path.suffix.lower() in {".jsonl", ".ndjson"} else "csv"
    delimiter = ","
    if kind == "csv":
        try:
            delimiter = csv.Sniffer().sniff(text[:65536], delimiters=",\t;|").delimiter
        except csv.Error:
            first = text.splitlines()[0]
            counts = {candidate: first.count(candidate) for candidate in (",", "\t", ";", "|")}
            delimiter = max(counts, key=counts.get)
    records, warnings = _payloads(path, kind, delimiter)
    stream["warnings"].extend(warnings)
    rows: list[dict[str, Any]] = []
    names: list[str] = []
    try:
        if kind == "jsonl":
            for number, payload in enumerate(records[:MAX_SAMPLE_RECORDS], 1):
                if not payload.strip():
                    continue
                try:
                    row = _flatten(_json(payload))
                except (ValueError, UnicodeError, RecursionError) as exc:
                    if "inspection limit" in str(exc) or "explicit parser schema" in str(exc):
                        raise ValueError(str(exc)) from exc
                    stream["warnings"].append(f"Record {number} is malformed: {exc}")
                    continue
                for name in row:
                    if name not in names:
                        names.append(name)
                if len(names) > MAX_FIELDS:
                    raise ValueError(f"Source exceeds the {MAX_FIELDS}-field inspection limit")
                rows.append(row)
        else:
            decoded = []
            for number, payload in enumerate(records, 1):
                try:
                    values = list(csv.reader(io.StringIO(payload.decode("utf-8-sig"), newline=""), delimiter=delimiter, strict=True))
                    if len(values) != 1:
                        raise ValueError("Expected one CSV record")
                    if not values[0]:
                        stream["warnings"].append("Blank CSV framing was detected; explicit per-source blank-line handling preserves original source ordinals.")
                        continue
                    decoded.append(values[0])
                except (csv.Error, UnicodeError, ValueError) as exc:
                    stream["warnings"].append(f"Record {number} is malformed: {exc}")
            if not decoded:
                raise ValueError("No valid CSV records in the sample")
            first = decoded[0]
            if len(first) > MAX_FIELDS:
                raise ValueError(f"Source exceeds the {MAX_FIELDS}-field inspection limit")
            if any(len(name) > 256 for name in first):
                raise ValueError("CSV sample contains overly long fields; review an explicit parser schema")
            header_names = len(set(first)) == len(first) and all(name and name not in MISSING and name.casefold() not in {"true", "false"} and any(char.isalpha() for char in name) and _inferred_type([name])[0] == "text" and not _iso(name) and all(ord(char) >= 32 for char in name) for name in first)
            evidence = any(len(row) == len(first) and any(_iso(item) or _inferred_type([item])[0] != "text" for item in row) for row in decoded[1:])
            has_header = bool(header_names and evidence)
            stream["has_header"] = has_header
            stream["warnings"].append("CSV header was suggested from names and typed data; confirm it." if has_header else "CSV header is unverified; column_N names preserve the first row as data. Review header and field names explicitly.")
            if not has_header and len(decoded) > MAX_SAMPLE_RECORDS:
                stream["warnings"].append(f"Sample limited to {MAX_SAMPLE_RECORDS} data records.")
            names = first if has_header else [f"column_{number}" for number in range(1, len(first) + 1)]
            for number, values in enumerate(decoded[1:] if has_header else decoded, 1):
                if len(values) != len(names):
                    stream["warnings"].append(f"Data record {number} has {len(values)} fields; expected {len(names)}.")
                else:
                    rows.append(dict(zip(names, values)))
            rows = rows[:MAX_SAMPLE_RECORDS]
        for name in names:
            values = [row.get(name) for row in rows]
            value_type, evidence = _inferred_type(values)
            examples = list(dict.fromkeys(_example(value) for value in values if value is not None))[:3]
            units = None
            if kind == "csv" and stream["has_header"] and (unit_match := re.search(r"\[([^\[\]\r\n]{1,128})\]\s*$", name)):
                units = unit_match.group(1).strip() or None
                if units:
                    evidence += f" Literal unit label [{units}] copied from the CSV header; physical interpretation and calibration remain unverified."
            field = {"name": name, "value_type": value_type, "units": units, "included": True, "examples": examples, "evidence": evidence}
            if kind == "jsonl":
                field["path"] = name
            stream["fields"].append(field)
            if ("binary64" in evidence and value_type == "text") or "leading zeros" in evidence:
                stream["warnings"].append(f"{name}: {evidence}")
        if not names or not rows:
            raise ValueError("No usable fields or data records in the sample")
        iso_names = [name for name in names if (present := [row[name] for row in rows if name in row and row[name] is not None and row[name] not in ("", "NA", "NaN")]) and all(_iso(value) for value in present)]
        if len(iso_names) == 1:
            stream["timestamp_field"] = iso_names[0]
            stream["timestamp_format"] = "iso8601"
            next(field for field in stream["fields"] if field["name"] == iso_names[0])["included"] = False
            stream["warnings"].append("ISO timestamp has an explicit UTC offset; its clock provenance remains unknown.")
        elif len(iso_names) > 1:
            stream["warnings"].append("Multiple ISO timestamp fields exist; explicitly choose the event-time field.")
        else:
            named_time = [name for name in names if re.sub(r"[^a-z0-9]", "", name.lower()) in {"time", "timestamp", "eventtime", "eventtimestamp", "datetime", "timens", "timestampns", "timems", "timestampms", "timeus", "timestampus"}]
            if len(named_time) == 1:
                stream["timestamp_field"] = named_time[0]
                next(field for field in stream["fields"] if field["name"] == named_time[0])["included"] = False
                stream["warnings"].append(f"Header {named_time[0]} suggests a clock field only. Its epoch, unit and UTC offset were not inferred; choose an explicit interpretation or clear the field to retain unknown event time.")
            stream["warnings"].append("No unique explicit-offset ISO timestamp was found. Numeric epochs and units are never inferred; choose an interpretation or retain unknown event time.")
        stream.update(parser_type=kind, delimiter=delimiter, sample_count=len(rows))
    except (ValueError, RecursionError) as exc:
        stream["fields"] = []
        stream["warnings"].append(str(exc))
    stream["warnings"] = stream["warnings"][:100]
    return stream


def _safe_source(root: Path, label: str) -> Path:
    # Imported lazily to keep the orchestration/configuration modules separate.
    from .explorer_management import contained_path
    return contained_path(root, label)


def _compatible_fields(reference: list[dict], candidate: list[dict]) -> bool:
    if len(reference) != len(candidate):
        return False
    for left, right in zip(reference, candidate):
        if left["value_type"] == "text" or right["value_type"] == left["value_type"]:
            continue
        if left["value_type"] in {"int64", "uint64", "float64"} and right["value_type"] in {"int64", "uint64", "float64"}:
            continue
        if right["value_type"] == "text" and ("No nonmissing" in right["evidence"] or "leading zeros" in right["evidence"]):
            continue
        return False
    return True


def _merged_fields(profiles: list[dict]) -> list[dict]:
    result = []
    for index, original in enumerate(profiles[0]["fields"]):
        fields = [profile["fields"][index] for profile in profiles]
        kinds = {field["value_type"] for field in fields}
        kind = original["value_type"]
        if len(kinds) > 1:
            if kinds <= {"int64", "float64"} and all(field["value_type"] != "int64" or "Binary64 exact range verified" in field["evidence"] for field in fields):
                kind = "float64"
            else:
                kind = "text"
        field = {**original, "value_type": kind}
        field["examples"] = list(dict.fromkeys(value for member in fields for value in member["examples"]))[:3]
        if len(profiles) > 1:
            field["evidence"] = (original["evidence"] + f" Combined bounded evidence from {len(profiles)} source files." +
                                 (f" Mixed sampled types {', '.join(sorted(kinds))} safely promoted to {kind}." if len(kinds) > 1 else ""))[:1024]
        result.append(field)
    return result


def probe_sources(root: Path, sources: list[str]) -> dict:
    if not sources or len(sources) > MAX_INPUT_FILES:
        raise ValueError(f"Select between 1 and {MAX_INPUT_FILES} source files")
    if len(set(sources)) != len(sources):
        raise ValueError("Select each source only once")
    folders: dict[str, list[dict]] = {}
    for index, source in enumerate(sorted(sources), 1):
        profile = _probe_one(_safe_source(root, source), source, index)
        folders.setdefault(Path(source).parent.as_posix(), []).append(profile)
    grouped: list[tuple[str, list[dict], bool]] = []
    for parent, profiles in folders.items():
        verified: dict[tuple, list[dict]] = {}
        headerless = []
        for profile in profiles:
            if profile["parser_type"] == "csv" and not profile["has_header"]:
                headerless.append(profile)
                continue
            signature = (profile["parser_type"], profile["delimiter"], tuple(field["name"] for field in profile["fields"]))
            verified.setdefault(signature, []).append(profile)
        for profile in headerless:
            matches = [members for members in verified.values()
                       if members[0]["parser_type"] == "csv" and members[0]["has_header"]
                       and members[0]["delimiter"] == profile["delimiter"]
                       and _compatible_fields(_merged_fields(members), profile["fields"])]
            if len(matches) == 1:
                members = matches[0]
                profile["warnings"].append("Headerless rolling chunk inherits its folder's verified header after sampled column widths and value types matched; per-source header handling preserves the first data row.")
                # Names and units come only from the observed header. The
                # chunk's original field values and type evidence remain.
                for field, named in zip(profile["fields"], members[0]["fields"]):
                    field.update(name=named["name"], units=named["units"], included=named["included"])
                members.append(profile)
            else:
                # Ambiguous same-width named schemas cannot safely identify a
                # headerless chunk; preserve an explicit anonymous stream.
                if len(matches) > 1:
                    profile["warnings"].append("Multiple folder headers could match this headerless chunk; column_N identities require review.")
                compatible_anonymous = [members for members in verified.values()
                                        if members[0]["parser_type"] == "csv" and not members[0]["has_header"]
                                        and members[0]["delimiter"] == profile["delimiter"]
                                        and _compatible_fields(_merged_fields(members), profile["fields"])]
                if compatible_anonymous:
                    compatible_anonymous[0].append(profile)
                else:
                    verified[("csv-headerless", profile["delimiter"], len(profile["fields"]), profile["source"])] = [profile]
        for members in verified.values():
            grouped.append((parent, members, any(member["has_header"] for member in members)))
    if len(grouped) > MAX_STREAMS:
        raise ValueError(f"Selection contains more than {MAX_STREAMS} distinct folder/schema groups; narrow the selection")
    streams = []
    folder_keys: dict[str, str] = {}
    used_keys: set[str] = set()
    per_folder_count: dict[str, int] = {}
    for index, (parent, members, has_header) in enumerate(grouped, 1):
        representative = next((member for member in members if member["has_header"]), members[0])
        stream = {**representative}
        if parent != ".":
            if parent not in folder_keys:
                base = _key(Path(parent).name.lower())
                candidate = base
                suffix = 2
                while candidate in used_keys:
                    candidate = f"{base}_{suffix}"
                    suffix += 1
                folder_keys[parent] = candidate
                used_keys.add(candidate)
            instrument_key = folder_keys[parent]
        else:
            instrument_key = f"instrument_{index}"
            while instrument_key in used_keys:
                instrument_key += "_source"
            used_keys.add(instrument_key)
        per_folder_count[parent] = per_folder_count.get(parent, 0) + 1
        number = per_folder_count[parent]
        stream_key = f"{instrument_key}.records" + (f"_{number}" if number > 1 and parent != "." else "")
        fields = _merged_fields([representative, *[member for member in members if member is not representative]])
        labels = sorted(member["source"] for member in members)
        options = [{"path": member["source"], **({"has_header": member["has_header"], "skip_blank_lines": True} if member["parser_type"] == "csv" else {})} for member in members]
        warnings = list(dict.fromkeys(note for member in members for note in member["warnings"]))
        if len(members) > 1:
            warnings.insert(0, f"{len(members)} source files were grouped by folder and compatible sampled schema; all files retain independent provenance.")
        stream.update(source=representative["source"], sources=labels, source_options=options,
                      group_label=parent if parent != "." else Path(representative["source"]).name,
                      source_count=len(members), sampled_source_count=len(members), sample_count=sum(member["sample_count"] for member in members),
                      instrument_key=instrument_key, stream_key=stream_key, fields=fields, has_header=has_header, warnings=warnings[:100])
        streams.append(stream)
    filename = "instruments.toml"
    suffix = 0
    while (root / filename).exists() or (root / filename).is_symlink():
        suffix += 1
        filename = "generated-instruments.toml" if suffix == 1 else f"generated-instruments_{suffix}.toml"
    common = Path(os.path.commonpath([str(Path(source).parent) for source in sources]))
    deployment = common.parts[0] if common.parts and common.as_posix() != "." else "New deployment"
    return {"streams": streams, "warnings": [NOTICE, POLICY_NOTICE], "suggested_filename": filename,
            "suggested_deployment_name": deployment, "suggested_platform_name": "Unknown platform"}


def _key(value: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._-")
    while ".." in result:
        result = result.replace("..", ".")
    return result[:128] or "value"


def _quoted(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _write_toml(data: dict) -> str:
    lines = ["# Generated by IAS Explorer. Review source schema and clock interpretation.",
             "# UUIDs are provisional archive-local identities; no hardware identity is inferred.", "[archive]"]
    def fields(mapping):
        lines.extend(f"{_quoted(key)} = {_quoted(value)}" for key, value in mapping.items() if value is not None)
    fields(data["archive"])
    for instrument in data["instruments"]:
        lines.extend(["", "[[instruments]]"])
        fields({key: value for key, value in instrument.items() if key != "streams"})
        for stream in instrument["streams"]:
            lines.extend(["", "[[instruments.streams]]"])
            fields({key: value for key, value in stream.items() if key not in {"parser", "channels"}})
            lines.append("[instruments.streams.parser]")
            fields({key: value for key, value in stream["parser"].items() if key not in {"types", "paths"}})
            for section in ("types", "paths"):
                if stream["parser"].get(section):
                    lines.append(f"[instruments.streams.parser.{section}]")
                    fields(stream["parser"][section])
            for channel in stream["channels"]:
                lines.extend(["", "[[instruments.streams.channels]]"])
                fields({key: value for key, value in channel.items() if key not in {"qc", "interpolation"}})
                lines.append("[instruments.streams.channels.qc]")
                fields(channel["qc"])
                lines.append("[instruments.streams.channels.interpolation]")
                fields(channel["interpolation"])
    return "\n".join(lines) + "\n"


def _draft_data(request: PreviewRequest) -> dict:
    instruments = {}
    channel_keys: set[str] = {draft.instrument_key for draft in request.streams} | {draft.stream_key for draft in request.streams}
    stream_keys: set[str] = set()
    for draft in request.streams:
        if draft.parser_type == "unsupported":
            raise ValueError(f"{draft.source}: an explicit parser schema is required for this unsupported source")
        if draft.stream_key in stream_keys:
            raise ValueError("Stream keys must be unique; combine source files during ingestion after creating the configuration")
        stream_keys.add(draft.stream_key)
        names = [field.name for field in draft.fields]
        if len(names) != len(set(names)) or not names:
            raise ValueError("Field names must be present and unique")
        chosen = [field for field in draft.fields if field.included]
        parser: dict[str, Any] = {"type": draft.parser_type, "types": {field.name: field.value_type for field in chosen}, "missing_values": draft.missing_values}
        if draft.parser_type == "csv":
            parser.update(delimiter=draft.delimiter, has_header=draft.has_header, fieldnames=names)
        else:
            parser["paths"] = {field.name: field.path or field.name for field in draft.fields}
        if draft.timestamp_field is not None:
            if draft.timestamp_field not in names:
                raise ValueError("Timestamp field must reference a declared field")
            if draft.timestamp_format == "none":
                raise ValueError("Choose an explicit timestamp interpretation or clear the timestamp field")
            parser["timestamp_field"] = draft.timestamp_field
            parser["timestamp_format"] = "labview" if draft.timestamp_format == "labview" else "iso8601"
            if draft.timestamp_format == "unix":
                if draft.timestamp_unit is None:
                    raise ValueError("Numeric Unix timestamps require an explicit unit; units are never inferred")
                parser["timestamp_unit"] = draft.timestamp_unit
            elif draft.timestamp_unit is not None:
                raise ValueError("Timestamp units apply only to explicitly selected Unix timestamps")
            if draft.timestamp_format == "labview" and draft.timestamp_utc_offset_seconds is not None:
                parser["timestamp_utc_offset_seconds"] = draft.timestamp_utc_offset_seconds
            elif draft.timestamp_format != "labview" and draft.timestamp_utc_offset_seconds is not None:
                raise ValueError("UTC offset seconds apply only to LabVIEW timestamps")
        elif draft.timestamp_format != "none" or draft.timestamp_unit is not None:
            raise ValueError("Select a timestamp field or retain the unknown event-time default")
        channels = []
        for field in chosen:
            candidate = f"{draft.instrument_key}.{_key(field.name)}"
            if candidate in channel_keys:
                candidate = f"{draft.stream_key}.{_key(field.name)}"
            suffix = 2
            key = candidate
            while key in channel_keys:
                key = f"{candidate}_{suffix}"
                suffix += 1
            channel_keys.add(key)
            channels.append({"key": key, "input_field": field.name, "value_type": field.value_type,
                "units": field.units, "physical": False, "qc": {"status": "not_evaluated"}, "interpolation": {"method": "none"}})
        stream = {"key": draft.stream_key, "uuid": str(uuid4()), "clock_id": f"{draft.instrument_key}.unknown_clock",
            "timestamp_basis": draft.timestamp_basis, "description": "Schema reviewed through IAS Explorer; source device identity and clock synchronization are unverified.",
            "parser": parser, "channels": channels}
        instrument = instruments.setdefault(draft.instrument_key, {"key": draft.instrument_key,
            "device_uuid": str(uuid4()), "installation_uuid": str(uuid4()), "role": draft.role,
            "manufacturer": draft.manufacturer, "model": draft.model, "serial_number": draft.serial_number,
            "description": "Provisional identity assigned by IAS Explorer; verify against deployment records.", "streams": []})
        for key in ("manufacturer", "model", "serial_number", "role"):
            if instrument[key] != getattr(draft, key):
                raise ValueError(f"Streams grouped as {draft.instrument_key} must agree on instrument metadata")
        instrument["streams"].append(stream)
    return {"archive": {"version": "0.2.0", "deployment_uuid": str(uuid4()), "deployment_name": request.deployment_name,
                        "platform_name": request.platform_name}, "instruments": list(instruments.values())}


def _sample_validation(root: Path, config, mappings: list[Mapping]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    streams = config.streams()
    if not mappings or len(mappings) > MAX_INPUT_FILES or len({mapping.path for mapping in mappings}) != len(mappings) or {mapping.stream for mapping in mappings} != set(streams):
        raise ValueError("Every selected source must have one reviewed mapping and every configured stream must have at least one source")
    for mapping in mappings:
        path = _safe_source(root, mapping.path)
        stream = streams[mapping.stream]
        if stream.parser.type not in {"csv", "jsonl"}:
            raise ValueError("The configuration wizard only supports reviewed CSV and JSONL schemas")
        names = list(stream.parser.fieldnames) if stream.parser.type == "csv" else list(set(stream.parser.types) | set(stream.parser.paths))
        if len(names) > MAX_FIELDS:
            raise ValueError("Configuration exceeds the field limit")
        if any(len(path.split(".")) > MAX_DEPTH + 1 for path in stream.parser.paths.values()):
            raise ValueError("JSON field path exceeds the nesting limit")
        if stream.parser.type != "csv" and (mapping.has_header is not None or mapping.skip_blank_lines):
            raise ValueError("Per-source CSV framing options cannot be applied to non-CSV sources")
        parser_config = stream.parser.model_copy(update={"has_header": mapping.has_header}) if mapping.has_header is not None else stream.parser
        parser = make_parser(parser_config)
        records, notes = _payloads(path, stream.parser.type, stream.parser.delimiter)
        warnings.extend(f"{mapping.path}: {note}" for note in notes)
        count = 0
        expected_json = set(stream.parser.types)
        if stream.parser.timestamp_field is not None:
            expected_json.add(stream.parser.timestamp_field)
        observed_json: set[str] = set()
        first_csv_record = True
        for number, payload in enumerate(records, 1):
            if mapping.skip_blank_lines and not payload.strip():
                continue
            if stream.parser.type == "jsonl" and not payload.strip():
                continue
            if stream.parser.type == "csv" and first_csv_record:
                first_csv_record = False
                if parser_config.has_header and parser.is_header(payload):
                    continue
            if count >= MAX_SAMPLE_RECORDS:
                break
            result = parser.parse(payload)
            count += 1
            if not result.valid:
                errors.append(f"{mapping.path}, sampled record {number}: {'; '.join(result.diagnostics)}")
            elif stream.parser.type == "jsonl":
                # Profile exact source decimal tokens, then compare with the
                # authoritative parser output. Never silently call rounded
                # JSON numbers lossless text or integer measurements.
                precise = _json(payload)
                for name in expected_json:
                    original: Any = precise
                    present = True
                    for part in stream.parser.paths.get(name, name).split("."):
                        if not isinstance(original, dict) or part not in original:
                            present = False
                            break
                        original = original[part]
                    if present:
                        observed_json.add(name)
                    if name in stream.parser.types and isinstance(original, Decimal):
                        parsed = result.fields.get(name)
                        try:
                            equivalent = parsed is not None and Decimal(str(parsed)) == original
                        except Exception:
                            equivalent = False
                        if not equivalent:
                            errors.append(f"{mapping.path}, sampled record {number}: JSON decimal precision for {name} is not preserved by the configured IAS parser; exclude it or supply a reviewed source schema.")
            for diagnostic in result.diagnostics:
                message = f"{mapping.path}, sampled record {number}: {diagnostic}"
                if diagnostic.startswith(("invalid_field:", "invalid_timestamp:")):
                    errors.append(message)
                else:
                    warnings.append(message)
            if len(errors) >= 100:
                break
        if stream.parser.type == "jsonl":
            for name in sorted(expected_json - observed_json):
                errors.append(f"{mapping.path}: configured JSON field {name} was not found in any sampled record; review source schema changes.")
        if not count:
            errors.append(f"{mapping.path}: no complete data records were available for parser validation")
        if stream.parser.timestamp_field is None:
            warnings.append(f"{mapping.path}: event time remains unknown; observations will not have inferred timestamps.")
    return list(dict.fromkeys(errors))[:100], list(dict.fromkeys(warnings))[:100]


def _draft_mappings(request: PreviewRequest) -> list[Mapping]:
    mappings = []
    for draft in request.streams:
        labels = draft.sources or [draft.source]
        if draft.source not in labels or len(set(labels)) != len(labels):
            raise ValueError("Source groups must include their representative and contain no duplicate paths")
        options = {option.path: option for option in draft.source_options}
        if len(options) != len(draft.source_options) or not set(options).issubset(set(labels)):
            raise ValueError("Per-source framing choices must belong to their source group")
        for label in labels:
            option = options.get(label)
            header = None
            blank = False
            if draft.parser_type == "csv":
                header = draft.has_header if len(labels) == 1 or not draft.has_header or option is None else option.has_header
                blank = option.skip_blank_lines if option is not None else False
            mappings.append(Mapping(path=label, stream=draft.stream_key, has_header=header, skip_blank_lines=blank))
    if len(mappings) > MAX_INPUT_FILES:
        raise ValueError(f"Configuration may map at most {MAX_INPUT_FILES} source files")
    return mappings


def preview_configuration(root: Path, request: PreviewRequest) -> dict:
    _filename(request.filename)
    mappings = []
    warnings = [NOTICE, POLICY_NOTICE]
    toml = ""
    errors = []
    try:
        streams = [draft for draft in request.streams
                   if draft.parser_type == "unsupported" or any(field.included for field in draft.fields)]
        if not streams:
            raise ValueError("Select at least one channel in a source to create a configuration")
        request = request.model_copy(update={"streams": streams})
        mappings = _draft_mappings(request)
        for mapping in mappings:
            _safe_source(root, mapping.path)
        toml = _write_toml(_draft_data(request))
        if len(toml.encode("utf-8")) > MAX_CONFIG_BYTES:
            raise ValueError("Generated configuration exceeds the size limit")
        config = parse_config(toml.encode("utf-8"))
        errors, sampled_warnings = _sample_validation(root, config, mappings)
        warnings.extend(sampled_warnings)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        errors.append(str(exc))
    return {"toml": toml, "validation": {"valid": not errors, "errors": errors, "warnings": warnings},
            "warnings": warnings, "mappings": [mapping.model_dump() for mapping in mappings],
            "digest": sha256(toml.encode("utf-8")).hexdigest()}


def save_configuration(root: Path, request: SaveRequest) -> dict:
    from .explorer_management import contained_path
    filename = _filename(request.filename)
    data = request.toml.encode("utf-8")
    if len(data) > MAX_CONFIG_BYTES:
        raise ValueError("Configuration exceeds the size limit")
    if sha256(data).hexdigest() != request.digest:
        raise ValueError("Configuration digest does not match the reviewed preview")
    config = parse_config(data)
    if config.archive.version != "0.2.0" or len(config.instruments) > MAX_STREAMS or len(config.streams()) > MAX_STREAMS:
        raise ValueError("Wizard configurations must use bounded IAS 0.2 schemas")
    errors, warnings = _sample_validation(root, config, request.sources)
    if errors:
        raise HTTPException(422, {"message": "Source samples do not match the reviewed configuration", "validation": {"valid": False, "errors": errors, "warnings": warnings}})
    path = contained_path(root, filename, exists=False)
    try:
        # O_EXCL prevents overwrites and races; O_NOFOLLOW also protects the
        # last path component on systems that provide it.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError as exc:
        raise HTTPException(409, "Configuration already exists; choose a new filename") from exc
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"path": filename, "label": filename, "streams": [{"key": stream.key, "label": stream.key} for stream in config.streams().values()]}


def create_configuration_router(import_root: Path | Callable[[], Path]) -> APIRouter:
    router = APIRouter(prefix="/explorer/configurations", tags=["Configuration builder"])

    def current_root() -> Path:
        return import_root() if callable(import_root) else import_root

    @router.post("/probe")
    def probe(body: ProbeRequest):
        return probe_sources(current_root(), body.sources)

    @router.post("/preview")
    def preview(body: PreviewRequest):
        return preview_configuration(current_root(), body)

    @router.post("", status_code=201)
    def save(body: SaveRequest):
        return save_configuration(current_root(), body)

    return router
