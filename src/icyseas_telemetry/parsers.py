"""Small, stateful parsers preserving source bytes and explicit diagnostics.

``make_parser(config).parse(payload, event_time_ns=...)`` is the extension
interface. Malformed framing produces ``valid=False``; a bad individual typed
value becomes ``None`` with a diagnostic so it can receive missing-value QC.
Parser instances belong to one stream and are used in acquisition order.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import struct
from dataclasses import dataclass, field
from datetime import date
from typing import Any, BinaryIO, Iterator

from .timeutil import ensure_ns, labview_ns, numeric_ns, parse_ns

_STRUCT_TYPES = {
    "int8": "b", "uint8": "B", "int16": "h", "uint16": "H",
    "int32": "i", "uint32": "I", "int64": "q", "uint64": "Q",
    "float32": "f", "float64": "d",
}


@dataclass
class ParsedRecord:
    fields: dict[str, Any] = field(default_factory=dict)
    event_time_ns: int | None = None
    source_timestamp: Any = None
    source_sequence: int | None = None
    diagnostics: list[str] = field(default_factory=list)
    valid: bool = True
    payload_encoding: str = "utf-8"
    payload: bytes = b""


def _get(config: Any, name: str, default: Any = None) -> Any:
    return config.get(name, default) if isinstance(config, dict) else getattr(config, name, default)


def _typed(value: Any, kind: str, missing: list[str]) -> Any:
    if value is None or (isinstance(value, str) and value in missing):
        return None
    if kind.endswith("[]") or kind.endswith("_array"):
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, (list, tuple)):
            raise ValueError("expected a numeric array")
        scalar_kind = kind[:-2] if kind.endswith("[]") else kind[:-6]
        return [_typed(item, scalar_kind, missing) for item in value]
    if kind in ("str", "text", "string"):
        return str(value)
    if kind == "bool":
        if value is True or value in ("true", "True", "1", 1):
            return True
        if value is False or value in ("false", "False", "0", 0):
            return False
        raise ValueError("expected boolean")
    if kind.startswith(("int", "uint")):
        if isinstance(value, bool):
            raise ValueError("boolean is not a numeric measurement")
        result = int(value)
        if isinstance(value, float) and result != value:
            raise ValueError("expected an integer")
        if kind not in ("int", "uint"):
            unsigned = kind.startswith("uint")
            bits = int(kind[4:] if unsigned else kind[3:])
            low, high = (0, 2**bits - 1) if unsigned else (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1)
            if not low <= result <= high:
                raise ValueError(f"outside {kind} range")
        elif kind == "uint" and result < 0:
            raise ValueError("expected an unsigned integer")
        return result
    if kind in ("float", "float32", "float64", "number"):
        if isinstance(value, bool):
            raise ValueError("boolean is not a numeric measurement")
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("nonfinite numeric value")
        if kind == "float32":
            # Enforce the declared width during parsing, before processing or
            # SQLite packing. Out-of-range input becomes a diagnosed missing
            # field through the common typed-field policy.
            result = struct.unpack("<f", struct.pack("<f", result))[0]
        return result
    raise ValueError(f"unsupported value type {kind!r}")


class RecordParser:
    """Base implementation for configured field typing and timestamp handling."""

    payload_encoding = "utf-8"

    def __init__(self, config: Any):
        self.config = config

    def is_header(self, payload: bytes) -> bool:
        return False

    def parse(self, payload: bytes, *, event_time_ns: int | None = None,
              source_timestamp: Any = None) -> ParsedRecord:
        result = ParsedRecord(payload=payload, payload_encoding=self.payload_encoding,
                              source_timestamp=source_timestamp)
        try:
            result.event_time_ns = ensure_ns(event_time_ns) if event_time_ns is not None else None
            self._decode(payload, result)
        except (ValueError, TypeError, KeyError, IndexError, UnicodeError, struct.error, csv.Error) as exc:
            result.valid = False
            result.diagnostics.append(f"parse_error: {exc}")
        if not result.valid:
            return result
        native = dict(result.fields)
        missing = _get(self.config, "missing_values", ["", "NA", "NaN"])
        for name, value in result.fields.items():
            if isinstance(value, str) and value in missing:
                result.fields[name] = None
        for name, kind in _get(self.config, "types", {}).items():
            try:
                result.fields[name] = _typed(native.get(name), kind, _get(self.config, "missing_values", ["", "NA", "NaN"]))
            except (ValueError, TypeError, OverflowError) as exc:
                result.fields[name] = None
                result.diagnostics.append(f"invalid_field:{name}: {exc}")
        timestamp_field = _get(self.config, "timestamp_field")
        if timestamp_field:
            timestamp = native.get(timestamp_field)
            if timestamp is not None and timestamp not in _get(self.config, "missing_values", ["", "NA", "NaN"]):
                result.source_timestamp = timestamp
                try:
                    unit = _get(self.config, "timestamp_unit")
                    if _get(self.config, "timestamp_format", "iso8601") == "labview":
                        offset = _get(self.config, "timestamp_utc_offset_seconds")
                        if offset is None:
                            result.event_time_ns = None
                            result.diagnostics.append("unresolved_time_reference: native LabVIEW timestamp retained; UTC interpretation not declared")
                        else:
                            result.event_time_ns = labview_ns(timestamp, offset)
                    elif unit:
                        result.event_time_ns = numeric_ns(timestamp, unit)
                    elif isinstance(timestamp, str):
                        result.event_time_ns = parse_ns(timestamp)
                    else:
                        raise ValueError("numeric source timestamps require timestamp_unit")
                except (ValueError, TypeError) as exc:
                    result.event_time_ns = None
                    result.diagnostics.append(f"invalid_timestamp: {exc}")
        sequence_field = _get(self.config, "sequence_field")
        if sequence_field and native.get(sequence_field) is not None:
            try:
                result.source_sequence = _typed(native[sequence_field], "int64", [])
            except (ValueError, TypeError, OverflowError) as exc:
                result.diagnostics.append(f"invalid_sequence: {exc}")
        integrity_fields = _get(self.config, "integrity_equal_fields")
        if integrity_fields:
            left, right = (native.get(name) for name in integrity_fields)
            if left is None or right is None or str(left).strip().casefold() != str(right).strip().casefold():
                result.valid = False
                result.diagnostics.append("integrity_fields_disagree: publisher's exported received/computed fields differ; original frame checksum not recomputed")
        return result

    def _decode(self, payload: bytes, result: ParsedRecord) -> None:
        raise NotImplementedError


class CSVParser(RecordParser):
    def __init__(self, config: Any):
        super().__init__(config)
        self.fieldnames = list(_get(config, "fieldnames", []))
        self._header_checked = False
        self._header_mismatch_payload: bytes | None = None

    def _row(self, payload: bytes) -> list[str]:
        rows = list(csv.reader(io.StringIO(payload.decode("utf-8-sig"), newline=""),
                               delimiter=_get(self.config, "delimiter", ","), strict=True))
        if len(rows) != 1:
            raise ValueError("expected one CSV record")
        return rows[0]

    def is_header(self, payload: bytes) -> bool:
        """Recognize only the first row; learn names when not configured."""
        if self._header_checked or not _get(self.config, "has_header", True):
            return False
        self._header_checked = True
        try:
            row = self._row(payload)
        except (ValueError, UnicodeError, csv.Error):
            return False
        if not self.fieldnames:
            if not row or len(set(row)) != len(row) or any(not name for name in row):
                return False
            self.fieldnames = row
            return True
        if row != self.fieldnames:
            self._header_mismatch_payload = payload
            return False
        return True

    def _decode(self, payload: bytes, result: ParsedRecord) -> None:
        if payload == self._header_mismatch_payload:
            self._header_mismatch_payload = None
            raise ValueError("CSV header does not match configured fieldnames")
        row = self._row(payload)
        if not self.fieldnames:
            raise ValueError("CSV requires fieldnames or a consumed header")
        if len(row) != len(self.fieldnames):
            raise ValueError(f"expected {len(self.fieldnames)} CSV fields, received {len(row)}")
        result.fields = dict(zip(self.fieldnames, row))


class JSONLParser(RecordParser):
    def _decode(self, payload: bytes, result: ParsedRecord) -> None:
        def reject_constant(value: str) -> None:
            raise ValueError(f"nonstandard JSON numeric constant {value}")

        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError(f"duplicate JSON key {key!r}")
                obj[key] = value
            return obj

        obj = json.loads(payload.decode("utf-8"), parse_constant=reject_constant,
                         object_pairs_hook=unique_object)
        if not isinstance(obj, dict):
            raise ValueError("JSONL records must be objects")
        result.fields = dict(obj)
        for name, path in _get(self.config, "paths", {}).items():
            value: Any = obj
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            result.fields[name] = value
        # JSON floats ordinarily become binary64. Re-read only a configured
        # timestamp with its original decimal token to avoid rounding away ns.
        timestamp_field = _get(self.config, "timestamp_field")
        if timestamp_field:
            precise = json.loads(payload.decode("utf-8"), parse_float=str)
            path = _get(self.config, "paths", {}).get(timestamp_field, timestamp_field)
            for part in path.split("."):
                precise = precise.get(part) if isinstance(precise, dict) else None
            result.fields[timestamp_field] = precise


class BinaryParser(RecordParser):
    payload_encoding = "binary"

    def _decode(self, payload: bytes, result: ParsedRecord) -> None:
        length = _get(self.config, "record_length")
        if length is None or len(payload) != length:
            raise ValueError(f"binary record requires {length} bytes; received {len(payload)}")
        prefix = "<" if _get(self.config, "endian", "little") == "little" else ">"
        for definition in _get(self.config, "fields", []):
            kind = _get(definition, "type")
            if kind not in _STRUCT_TYPES:
                raise ValueError(f"unsupported binary type {kind!r}")
            count = _get(definition, "count", 1)
            offset = _get(definition, "offset")
            if not isinstance(count, int) or count < 1 or not isinstance(offset, int) or offset < 0:
                raise ValueError("binary count must be positive and offset nonnegative")
            values = struct.unpack_from(prefix + str(count) + _STRUCT_TYPES[kind], payload, offset)
            result.fields[_get(definition, "name")] = values[0] if count == 1 else list(values)


class NMEAParser(RecordParser):
    """RMC/GGA with checksum validation and stream-local dated time context."""

    def __init__(self, config: Any):
        super().__init__(config)
        self._reference_ns: int | None = None

    @staticmethod
    def _time(value: str) -> tuple[str, int]:
        match = re.fullmatch(r"(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?", value)
        if not match:
            raise ValueError("invalid NMEA time")
        hour, minute, second, fraction = match.groups()
        if int(hour) > 23 or int(minute) > 59 or int(second) > 59:
            raise ValueError("NMEA time outside clock bounds")
        ns = ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 1_000_000_000
        ns += int((fraction or "").ljust(9, "0"))
        return f"{hour}:{minute}:{second}" + (f".{fraction}" if fraction else ""), ns

    @staticmethod
    def _coordinate(value: str, hemisphere: str, latitude: bool) -> float | None:
        if not value:
            return None
        degrees_width = 2 if latitude else 3
        degrees, minutes = int(value[:degrees_width]), float(value[degrees_width:])
        limit = 90 if latitude else 180
        if not math.isfinite(minutes) or not 0 <= minutes < 60 or not 0 <= degrees <= limit or (degrees == limit and minutes != 0):
            raise ValueError("invalid NMEA coordinate")
        if hemisphere not in (("N", "S") if latitude else ("E", "W")):
            raise ValueError("invalid NMEA hemisphere")
        return (degrees + minutes / 60) * (-1 if hemisphere in ("S", "W") else 1)

    def _decode(self, payload: bytes, result: ParsedRecord) -> None:
        text = payload.decode("ascii").strip()
        if not text.startswith("$") or "*" not in text:
            raise ValueError("NMEA sentence requires framing and checksum")
        body, checksum = text[1:].rsplit("*", 1)
        if not re.fullmatch(r"[0-9a-fA-F]{2}", checksum):
            raise ValueError("invalid NMEA checksum syntax")
        expected = 0
        for char in body:
            expected ^= ord(char)
        if expected != int(checksum, 16):
            raise ValueError("NMEA checksum mismatch")
        parts = body.split(",")
        if not re.fullmatch(r"[A-Z]{2}(RMC|GGA)", parts[0]):
            raise ValueError("unsupported NMEA sentence (RMC and GGA supported)")
        sentence = parts[0][-3:]
        if len(parts) < (10 if sentence == "RMC" else 11):
            raise ValueError("incomplete NMEA sentence")
        clock, time_of_day_ns = self._time(parts[1])
        result.source_timestamp = parts[1]
        result.fields = {"talker": parts[0][:2], "sentence_type": sentence, "time": parts[1]}
        if sentence == "RMC":
            raw_date = parts[9]
            if not re.fullmatch(r"\d{6}", raw_date):
                raise ValueError("RMC requires a calendar date")
            # Explicit fixed pivot: NMEA years 80..99 => 1980..1999; 00..79 => 2000..2079.
            year = int(raw_date[4:6])
            calendar = date((1900 if year >= 80 else 2000) + year, int(raw_date[2:4]), int(raw_date[:2]))
            result.source_timestamp = {"date": raw_date, "time": parts[1]}
            result.event_time_ns = parse_ns(f"{calendar.isoformat()}T{clock}Z")
            result.fields.update(date=calendar.isoformat(), status=parts[2],
                                 latitude=self._coordinate(parts[3], parts[4], True),
                                 longitude=self._coordinate(parts[5], parts[6], False),
                                 speed_knots=float(parts[7]) if parts[7] else None,
                                 course=float(parts[8]) if parts[8] else None,
                                 fix_valid=parts[2] == "A")
            if parts[2] != "A":
                result.valid = False
                result.diagnostics.append("invalid_fix: RMC status is not active")
        else:
            if result.event_time_ns is not None:
                # GGA has no absolute native date. An explicit per-record time
                # takes precedence over inference from an earlier RMC.
                pass
            elif self._reference_ns is not None:
                day_ns = 86_400_000_000_000
                reference_day, reference_clock = divmod(self._reference_ns, day_ns)
                difference = time_of_day_ns - reference_clock
                if difference < -day_ns // 2:
                    reference_day += 1
                elif difference > day_ns // 2:
                    reference_day -= 1
                result.event_time_ns = ensure_ns(reference_day * day_ns + time_of_day_ns)
            elif result.event_time_ns is None:
                result.diagnostics.append("missing_date: GGA has no calendar date or RMC reference")
            quality = int(parts[6])
            result.fields.update(latitude=self._coordinate(parts[2], parts[3], True),
                                 longitude=self._coordinate(parts[4], parts[5], False),
                                 fix_quality=quality, fix_valid=quality > 0,
                                 satellites=int(parts[7]) if parts[7] else None,
                                 hdop=float(parts[8]) if parts[8] else None,
                                 altitude=float(parts[9]) if parts[9] else None,
                                 altitude_units=parts[10])
            if quality <= 0:
                result.valid = False
                result.diagnostics.append("invalid_fix: GGA fix quality is zero")
        if result.valid and result.event_time_ns is not None:
            if self._reference_ns is None or result.event_time_ns > self._reference_ns:
                self._reference_ns = result.event_time_ns


def make_parser(config: Any) -> RecordParser:
    """Build a parser from a validated ParserConfig (or equivalent mapping)."""
    classes = {"csv": CSVParser, "jsonl": JSONLParser, "binary": BinaryParser, "nmea": NMEAParser}
    kind = _get(config, "type")
    if kind not in classes:
        raise ValueError(f"unsupported parser type {kind!r}")
    return classes[kind](config)


def iter_csv_records(source: BinaryIO, delimiter: str = ",") -> Iterator[bytes]:
    """Yield logical CSV records byte-for-byte, including quoted newlines.

    The CSV reader only determines framing; parse() performs field validation.
    Undecodable or unclosed records are still yielded for diagnosis/preservation.
    """
    consumed: list[bytes] = []

    def lines() -> Iterator[str]:
        for line in source:
            consumed.append(line)
            yield line.decode("utf-8-sig")

    reader = csv.reader(lines(), delimiter=delimiter, strict=True)
    while True:
        consumed.clear()
        try:
            next(reader)
        except StopIteration:
            return
        except (UnicodeError, csv.Error):
            if consumed:
                yield b"".join(consumed)
            # A Unicode error closes the line generator; preserve all remaining
            # lines individually rather than dropping bytes after the bad line.
            for line in source:
                yield line
            return
        yield b"".join(consumed)
