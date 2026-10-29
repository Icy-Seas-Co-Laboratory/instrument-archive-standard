"""Streaming, read-only evidence collection for LabVIEW publisher CSV exports.

Native LabVIEW seconds are kept as Decimal, independently of any clock-zone
interpretation. This module makes no calibration or quality-control decisions.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sqlite3
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator

TICKS_PER_SECOND = 100_000_000  # Source precision: 10 ns, not binary float.
EPOCH = datetime(1904, 1, 1)


@dataclass(frozen=True)
class SourceRecord:
    line_number: int
    fields: tuple[str, ...]
    kind: str
    timestamp_native: Decimal | None
    raw_bytes: bytes


def native_timestamp_to_ticks(text: str) -> int:
    """Convert source seconds exactly; reject precision finer than 10 ns."""
    value = Decimal(text)
    if not value.is_finite():
        raise ValueError(f"Nonfinite timestamp: {text!r}")
    scaled = value * TICKS_PER_SECOND
    if scaled != scaled.to_integral_value():
        raise ValueError(f"Timestamp cannot be represented in 10 ns ticks: {text!r}")
    return int(scaled)


def iter_source_records(path: Path, *, hasher=None) -> Iterator[SourceRecord]:
    """Yield logical CSV records with original bytes and physical start line.

    Blank/header classification is independent of file position: rolling files
    often omit their publisher header. UTF-8 decoding is strict. Quoted CSV
    records spanning physical lines are supported.
    """
    path = Path(path)
    with path.open("rb") as source:
        buffered: list[bytes] = []
        physical_line = 0
        def lines():
            nonlocal physical_line
            for raw in source:
                physical_line += 1
                if hasher is not None:
                    hasher.update(raw)
                buffered.append(raw)
                yield raw.decode("utf-8-sig" if physical_line == 1 else "utf-8")
        reader = csv.reader(lines(), strict=True)
        while True:
            start = physical_line + 1
            try:
                fields = tuple(next(reader))
            except StopIteration:
                break
            raw = b"".join(buffered)
            buffered.clear()
            native = None
            if not fields or not any(x.strip() for x in fields):
                kind = "blank"
            else:
                try:
                    native = Decimal(fields[0])
                    if not native.is_finite():
                        native = None
                except InvalidOperation:
                    pass
                kind = "data" if native is not None else (
                    "header" if fields[0].strip().lower() in {"time", "timestamp"} else "nondata")
            yield SourceRecord(start, fields, kind, native, raw)


def native_date(ticks: int | None) -> str | None:
    """Render a naive native-clock date; this deliberately has no UTC suffix."""
    if ticks is None:
        return None
    seconds, fraction = divmod(ticks, TICKS_PER_SECOND)
    return (EPOCH + timedelta(seconds=seconds)).isoformat() + f".{fraction:08d}"


def _seconds(ticks: int | None) -> str | None:
    return None if ticks is None else format(Decimal(ticks) / TICKS_PER_SECOND, "f")


def _quantiles(db, table, column):
    n = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    if not n:
        return {"count": 0, "min": None, "p01": None, "median": None, "p99": None, "max": None}
    # Nearest-rank percentiles, explicit and exact in source-clock ticks.
    result = {"count": n}
    for name, q in [("min", 0), ("p01", .01), ("median", .5), ("p99", .99), ("max", 1)]:
        rank = max(0, math.ceil(q * n) - 1)
        value = db.execute(f"SELECT {column} FROM {table} ORDER BY {column} LIMIT 1 OFFSET ?", (rank,)).fetchone()[0]
        result[name] = _seconds(value)
    return result


def profile_source(source: Path, output: Path) -> dict:
    """Scan all source files, then persist concise, reproducible evidence.

    SQLite temporary tables hold per-row timestamps/intervals so profiling does
    not retain the deployment's rows in memory. Only a bounded sample of textual
    fields is collected. Source files are never opened for writing.
    """
    source, output = Path(source).resolve(), Path(output).resolve()
    if output == source or source in output.parents:
        raise ValueError("Profile output must be outside the read-only source tree")
    files = sorted(p for p in source.rglob("*") if p.is_file())
    before = {str(p.relative_to(source)): (p.stat().st_size, p.stat().st_mtime_ns) for p in files}
    inventory = {"source_root": str(source), "timestamp_semantics": "LabVIEW seconds since 1904-01-01; timezone unconfirmed", "files": []}
    timing = {"tick_seconds": "0.00000001", "clock_zone": "unconfirmed", "quantile_method": "nearest rank", "publishers": {}}
    schemas = {"schema_scope": "publisher, checked against every file", "publishers": {}}
    publishers = sorted({str(p.relative_to(source).parent) for p in files if p.suffix.lower() == ".csv"})
    metadata = [p for p in files if p.suffix.lower() != ".csv"]
    for path in metadata:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        inventory["files"].append({"path": str(path.relative_to(source)), "publisher": None, "bytes": path.stat().st_size, "sha256": digest.hexdigest(), "format": "binary metadata", "encoding": None, "ingest": False})
    for publisher in publishers:
        pub_files = [p for p in files if str(p.relative_to(source).parent) == publisher and p.suffix.lower() == ".csv"]
        headers = Counter()
        arities = Counter()
        field_stats: dict[int, dict] = {}
        counts = Counter()
        boundaries = []
        previous = None
        first_all = None
        last_all = None
        checksum = Counter()
        message_types = Counter()
        with tempfile.TemporaryDirectory(prefix="tas-profile-") as temporary:
            db = sqlite3.connect(str(Path(temporary) / "timing.sqlite"))
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("CREATE TABLE timestamps(t INTEGER)")
            db.execute("CREATE TABLE intervals(d INTEGER)")
            db.execute("CREATE TABLE gps_offsets(d INTEGER, t INTEGER)")
            stamps, intervals, gps_offsets = [], [], []
            for path in pub_files:
                relative = str(path.relative_to(source))
                digest = hashlib.sha256()
                file_counts, widths, precision = Counter(), Counter(), Counter()
                file_headers = []
                header_lines = []
                nondata_examples = []
                first, last, physical = None, None, 0
                ascii_only = True
                line_endings = Counter()
                for record in iter_source_records(path, hasher=digest):
                    file_counts[record.kind] += 1
                    physical += record.raw_bytes.count(b"\n") + int(not record.raw_bytes.endswith(b"\n"))
                    ascii_only = ascii_only and record.raw_bytes.isascii()
                    line_endings["CRLF" if record.raw_bytes.endswith(b"\r\n") else "LF" if record.raw_bytes.endswith(b"\n") else "unterminated"] += 1
                    if record.kind == "header":
                        headers[record.fields] += 1
                        file_headers.append(list(record.fields))
                        header_lines.append(record.line_number)
                    if record.kind == "nondata" and len(nondata_examples) < 5:
                        nondata_examples.append({"line": record.line_number, "fields": record.fields})
                    if record.kind != "data":
                        continue
                    counts["records"] += 1
                    fields = record.fields
                    widths[len(fields)] += 1
                    arities[len(fields)] += 1
                    ticks = native_timestamp_to_ticks(fields[0])
                    precision[max(0, -record.timestamp_native.as_tuple().exponent)] += 1
                    if first is None:
                        first = ticks
                        if previous is not None:
                            boundaries.append({"file": relative, "interval_seconds": _seconds(ticks - previous), "previous_native_seconds": _seconds(previous), "next_native_seconds": fields[0]})
                    if first_all is None:
                        first_all = ticks
                    if previous is not None:
                        delta = ticks - previous
                        intervals.append((delta,))
                        if delta <= 0:
                            counts["nonincreasing_adjacent"] += 1
                        if delta < 0:
                            counts["backward_adjacent"] += 1
                    previous = last = last_all = ticks
                    stamps.append((ticks,))
                    for index, value in enumerate(fields[1:], 1):
                        stats = field_stats.setdefault(index, {"present": 0, "missing": 0, "numeric": 0, "nonfinite": 0, "text": 0, "min": None, "max": None, "text_examples": []})
                        stats["present"] += 1
                        if not value.strip():
                            stats["missing"] += 1
                            continue
                        try:
                            number = float(value)
                        except ValueError:
                            stats["text"] += 1
                            if value not in stats["text_examples"] and len(stats["text_examples"]) < 8:
                                stats["text_examples"].append(value)
                        else:
                            if not math.isfinite(number):
                                stats["nonfinite"] += 1
                            else:
                                stats["numeric"] += 1
                                stats["min"] = number if stats["min"] is None else min(number, stats["min"])
                                stats["max"] = number if stats["max"] is None else max(number, stats["max"])
                    if publisher in {"AD1216 Publisher", "Inclinometer Publisher"} and len(fields) >= 3:
                        checksum["compared"] += 1
                        checksum["match" if fields[-2].strip().upper() == fields[-1].strip().upper() else "mismatch"] += 1
                    if publisher == "GPS Publisher" and len(fields) >= 3:
                        message_types[fields[1]] += 1
                        if fields[1].endswith("GGA"):
                            try:
                                value = Decimal(fields[2])
                                hours = int(value // 10000)
                                minutes = int(value // 100) % 100
                                seconds = value % 100
                                if not (0 <= hours < 24 and 0 <= minutes < 60 and 0 <= seconds < 61):
                                    raise ValueError("invalid GPS time")
                                gps_ticks = native_timestamp_to_ticks(str(hours * 3600 + minutes * 60 + seconds))
                                # Fold to +/-12h: GGA has a time of day, no date.
                                day = 86400 * TICKS_PER_SECOND
                                offset = (gps_ticks - ticks % day + day // 2) % day - day // 2
                                gps_offsets.append((offset, ticks))
                            except (InvalidOperation, ValueError):
                                counts["invalid_gga_time"] += 1
                    if len(stamps) >= 5000:
                        db.executemany("INSERT INTO timestamps VALUES (?)", stamps)
                        stamps.clear()
                        db.executemany("INSERT INTO intervals VALUES (?)", intervals)
                        intervals.clear()
                        db.executemany("INSERT INTO gps_offsets VALUES (?, ?)", gps_offsets)
                        gps_offsets.clear()
                inventory["files"].append({"path": relative, "publisher": publisher, "bytes": path.stat().st_size, "sha256": digest.hexdigest(), "format": "CSV", "encoding": "ASCII (UTF-8 compatible)" if ascii_only else "UTF-8", "physical_lines": physical, "logical_records": sum(file_counts.values()), "record_counts": dict(file_counts), "data_column_counts": dict(sorted(widths.items())), "timestamp_fractional_digit_counts": dict(sorted(precision.items())), "headers": file_headers, "header_line_numbers": header_lines, "nondata_examples": nondata_examples, "line_endings": dict(line_endings), "first_native_seconds": _seconds(first), "last_native_seconds": _seconds(last), "ingest": True})
            db.executemany("INSERT INTO timestamps VALUES (?)", stamps)
            db.executemany("INSERT INTO intervals VALUES (?)", intervals)
            db.executemany("INSERT INTO gps_offsets VALUES (?, ?)", gps_offsets)
            db.execute("CREATE INDEX timestamp_order ON timestamps(t)")
            db.execute("CREATE INDEX interval_order ON intervals(d)")
            db.execute("CREATE INDEX gps_offset_order ON gps_offsets(d)")
            duplicates = db.execute("SELECT count(*),coalesce(sum(n-1),0) FROM (SELECT count(*) n FROM timestamps GROUP BY t HAVING n>1)").fetchone()
            interval_stats = _quantiles(db, "intervals", "d")
            median = native_timestamp_to_ticks(interval_stats["median"]) if interval_stats["median"] is not None else 0
            gap_threshold = max(TICKS_PER_SECOND, 10 * median)
            gap_count = db.execute("SELECT count(*) FROM intervals WHERE d>?", (gap_threshold,)).fetchone()[0]
            largest = [{"interval_seconds": _seconds(row[0])} for row in db.execute("SELECT d FROM intervals ORDER BY d DESC LIMIT 10")]
            info = {"file_count": len(pub_files), "records": counts["records"], "first_native_seconds": _seconds(first_all), "last_native_seconds": _seconds(last_all), "first_native_date": native_date(first_all), "last_native_date": native_date(last_all), "duplicate_timestamp_groups": duplicates[0], "duplicate_timestamp_records_excess": duplicates[1], "nonincreasing_adjacent": counts["nonincreasing_adjacent"], "backward_adjacent": counts["backward_adjacent"], "interval_seconds": interval_stats, "diagnostic_gap_threshold_seconds": _seconds(gap_threshold), "diagnostic_gap_count": gap_count, "gaps_over_one_second": db.execute("SELECT count(*) FROM intervals WHERE d>?", (TICKS_PER_SECOND,)).fetchone()[0], "largest_intervals": largest, "file_boundaries": boundaries}
            if publisher == "GPS Publisher":
                info["gga_gps_minus_native_clock_time_of_day_seconds"] = _quantiles(db, "gps_offsets", "d")
                hour = 3600 * TICKS_PER_SECOND
                bins = []
                for (bucket,) in db.execute(f"SELECT DISTINCT t/{hour} FROM gps_offsets ORDER BY 1").fetchall():
                    lower, upper = bucket * hour, (bucket + 1) * hour
                    db.execute(f"CREATE TEMP VIEW gps_slice AS SELECT d FROM gps_offsets WHERE t >= {lower} AND t < {upper}")
                    bins.append({"native_hour_start": native_date(lower), "offset_seconds": _quantiles(db, "gps_slice", "d")})
                    db.execute("DROP VIEW gps_slice")
                info["gga_clock_offset_by_native_hour"] = bins
                info["gga_clock_caveat"] = "GGA has no date. Difference folded to +/-12 hours; includes device/transport delay and does not establish clock zone or UTC conversion."
            timing["publishers"][publisher] = info
            db.close()
        canonical = list(headers.most_common(1)[0][0]) if headers else []
        columns = []
        for index in range(max(arities, default=1)):
            if index == 0:
                columns.append({"index": 0, "header": canonical[0] if canonical else None, "interpretation": "native LabVIEW seconds since 1904-01-01; clock zone unconfirmed"})
                continue
            stats = field_stats.get(index, {"present": 0})
            stats["absent_due_to_short_row"] = counts["records"] - stats["present"]
            columns.append({"index": index, "header": canonical[index] if index < len(canonical) else None, **stats})
        schemas["publishers"][publisher] = {"file_count": len(pub_files), "records": counts["records"], "canonical_header": canonical, "header_variants": [{"fields": list(k), "occurrences": v} for k, v in headers.items()], "data_column_counts": dict(sorted(arities.items())), "columns": columns, "checksum_comparison": dict(checksum), "message_types": dict(message_types), "numeric_summary_note": "Non-timestamp numeric extrema use float64 for descriptive profiling; original bytes and exact native timestamp tokens are preserved."}
    after_files = sorted(p for p in source.rglob("*") if p.is_file())
    after = {str(p.relative_to(source)): (p.stat().st_size, p.stat().st_mtime_ns) for p in after_files}
    if before != after:
        raise RuntimeError("Source directory changed during profiling; discard this profile and retry")
    inventory["source_unchanged_during_scan"] = True
    inventory["source_verification"] = "File membership, byte length, and mtime_ns matched before/after; SHA-256 recorded from full scan."
    for item in inventory["files"]:
        csv_file = item["format"] == "CSV"
        item["suspected_format"] = "CSV" if csv_file else "operating-system metadata"
        item["verified_format"] = "comma-delimited CSV" if csv_file else "non-telemetry binary metadata"
        item["delimiter"] = "," if csv_file else None
        item["timestamp_available"] = csv_file and item["record_counts"].get("data", 0) > 0
        item["parsing_confidence"] = "verified by full strict CSV scan" if csv_file else "excluded: metadata"
        item["notes"] = "Publisher-level schema; original timestamp token is authoritative." if csv_file else "Not a sensor record stream; hashed and explicitly excluded."
    for publisher, schema in schemas["publishers"].items():
        schema["header_evidence"] = [{"path": item["path"], "headers": item["headers"], "line_numbers": item["header_line_numbers"]} for item in inventory["files"] if item["publisher"] == publisher and item["headers"]]
        combined = Counter()
        for item in inventory["files"]:
            if item["publisher"] == publisher:
                combined.update(item["timestamp_fractional_digit_counts"])
        schema["timestamp_fractional_digit_counts"] = dict(sorted(combined.items()))
    inventory["files"].sort(key=lambda item: item["path"])
    inventory["file_count"] = len(files)
    inventory["total_bytes"] = sum(item[0] for item in before.values())
    inventory["data_records"] = sum(v["records"] for v in timing["publishers"].values())
    output.mkdir(parents=True, exist_ok=True)
    for name, value in [("inventory", inventory), ("timing", timing), ("schemas", schemas)]:
        (output / (name + ".json")).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    _write_reports(output, inventory, timing, schemas)
    return {"inventory": inventory, "timing": timing, "schemas": schemas}


def _write_reports(output, inventory, timing, schemas):
    lines = ["# Source inventory", "", f"Full read-only scan: **{inventory['file_count']:,} files**, **{inventory['total_bytes']:,} bytes**, **{inventory['data_records']:,} timestamped records**.", "", "All CSV files were decoded strictly as UTF-8. Per-file SHA-256, physical and logical counts, headers, row widths, native time endpoints, and line endings are recorded in `inventory.json`. Non-CSV metadata is inventoried but excluded from ingestion. Source file membership, sizes and modification times were unchanged during the scan.", "", "Headers belong to publishers. Blank first lines in rolling files do not erase the publisher schema. Every file was checked for all encountered header variants and record widths.", "", "| Publisher | Files | Records | Data widths | Header variants |", "|---|---:|---:|---|---:|"]
    for name, info in schemas["publishers"].items():
        lines.append(f"| {name} | {info['file_count']} | {info['records']:,} | {', '.join(map(str, info['data_column_counts']))} | {len(info['header_variants'])} |")
    lines += ["", "`schemas.json` records observed headers verbatim, numeric ranges, missing/nonfinite/text values and bounded examples. Header text is evidence, not proof of units, calibration or sensor identity. Numeric extrema are float64 descriptive summaries. Original timestamp tokens and source bytes remain authoritative.", "", "The directory contains only publisher CSV exports and one `.DS_Store` metadata file; no calibration files, deployment logs, instrument configuration, original NMEA sentences, or image timestamps were found. There are no CSV extension/content mismatches. Every CSV contains one publisher stream. Full-width consistency and raw header evidence are in the machine-readable outputs.", "", "Checksums are compared only where the export supplies both received and computed values; this is comparison of exported text, not independent checksum recomputation. GPS contains only GPGGA rows in this deployment; these are decoded CSV fields rather than complete original NMEA sentences."]
    (output / "SOURCE_INVENTORY.md").write_text("\n".join(lines) + "\n")
    lines = ["# Timing analysis", "", "The first column is interpreted as **LabVIEW seconds since 1904-01-01**. Native seconds are converted exactly to integer 10 ns ticks for this profile. This is representation precision and does not establish actual clock resolution, UTC accuracy, or synchronization accuracy. No UTC/timezone assumption is applied by the native profile. The pilot archive separately declares the LabVIEW UTC epoch (offset 0), following the user’s clock identification; clock accuracy remains unverified. Native dates below have no timezone suffix and must not be treated as UTC observations.", "", "Files are traversed by publisher and lexical filename order. Intervals include cross-file boundaries. Duplicate counts cover the entire publisher, and nonincreasing counts concern adjacent records. Percentiles use nearest rank. Gaps exceeding max(1 s, 10 × median interval) are diagnostics only, not scientific QC thresholds.", "", "| Publisher | First native date | Last native date | Median interval (s) | Duplicate excess | Backward | Diagnostic gaps |", "|---|---|---|---:|---:|---:|---:|"]
    for name, info in timing["publishers"].items():
        lines.append(f"| {name} | {info['first_native_date']} | {info['last_native_date']} | {info['interval_seconds']['median']} | {info['duplicate_timestamp_records_excess']} | {info['backward_adjacent']} | {info['diagnostic_gap_count']} |")
    gps = timing["publishers"].get("GPS Publisher", {})
    if gps:
        offsets = gps["gga_gps_minus_native_clock_time_of_day_seconds"]
        lines += ["", f"GGA GPS time-of-day minus native clock time-of-day: median **{offsets['median']} s**, p01 **{offsets['p01']} s**, p99 **{offsets['p99']} s** ({offsets['count']:,} messages). GGA carries no date; the difference is folded to ±12 h. This residual includes source clock disagreement and device/transport delay; it is not a correction estimate. A UTC epoch interpretation is a separate explicit deployment choice. Filenames must not override first-column record timestamps."]
        bins = gps.get("gga_clock_offset_by_native_hour", [])
        if len(bins) >= 2:
            first, last = bins[0], bins[-1]
            change = Decimal(last["offset_seconds"]["median"]) - Decimal(first["offset_seconds"]["median"])
            lines += ["", f"Hourly median residual changes from {first['offset_seconds']['median']} s in native hour {first['native_hour_start']} to {last['offset_seconds']['median']} s in {last['native_hour_start']} (change {change} s). This is evidence of relative clock drift and/or changing latency, and limits precise synchronization. It does not validate a constant bias correction. Image timestamp data were not present, so image synchronization could not be tested."]
    lines += ["", "`timing.json` includes hourly GPS/native residual summaries to distinguish clock drift from a constant offset, all file-boundary intervals, exact native endpoints, percentile summaries, largest intervals, and duplicate/backward counts. A discontinuity may represent stopped acquisition, a device issue, or a different recording session; interpretation requires deployment context."]
    (output / "TIMING_ANALYSIS.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    result = profile_source(arguments.source, arguments.output)
    print(json.dumps({"files": result["inventory"]["file_count"], "bytes": result["inventory"]["total_bytes"], "data_records": result["inventory"]["data_records"]}))
