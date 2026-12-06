"""Complete, bounded-memory source accounting for declared DPI publisher profiles.

Preflight is read-only. Reports describe preservation/parser acceptance separately
from scientific readiness; no GPS clock correction is calculated or applied.
"""
from __future__ import annotations

from collections import Counter
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from typing import Iterable

from .dpi_profile import iter_source_records
from .dpi_registry import PUBLISHERS
from .parsers import _typed
from .publisher_profiles import (
    DECIMAL_FLOWMETER, build_configuration, get_profile, profile_for_header,
    profile_for_width,
)
from .storage import digest_file
from .timeutil import labview_ns

PREFLIGHT_VERSION = 1
FROZEN_GPS_THRESHOLD_NS = 5_000_000_000
ANCILLARY_DIRECTORIES = frozenset({
    "Basler Camera", "RelayManager", "Flight Control", "Depth Plots",
    "Depth Plots Fluorometers", "CTD Comparison", "Main Data Chart",
    "Salinity Difference", "Secondary Data Chart", "Salinity Delta", "Data Chart",
    "Depth Plots ECOs",
})
COUNT_KEYS = (
    "data", "nondata", "headers", "blanks", "records", "parsed_records", "rejected_records",
    "samples", "invalid_fields", "missing_fields", "integrity_failures", "invalid_timestamps", "missing_timestamps",
    "untimed_records", "schema_mismatch_rows", "backward_steps", "duplicate_adjacent",
    "gps_rows", "gps_invalid_times", "gps_frozen_reference_rows",
)


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _relative(value: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\\" in value or path.as_posix() != value:
        raise ValueError(f"Expected a normalized relative POSIX path: {value!r}")
    return value


def _paths(source: Path) -> tuple[list[Path], list[str]]:
    files, errors = [], []
    for directory, directories, names in os.walk(source, followlinks=False):
        parent = Path(directory)
        for name in sorted(directories):
            path = parent / name
            if path.is_symlink():
                errors.append(f"Symlink is not a portable publisher source: {path.relative_to(source).as_posix()}")
        directories[:] = sorted(name for name in directories if not (parent / name).is_symlink())
        for name in sorted(names):
            path = parent / name
            if path.is_symlink() or not path.is_file():
                errors.append(f"Source is not an ordinary file: {path.relative_to(source).as_posix()}")
            else:
                files.append(path)
    return sorted(files), errors


def _clock(time_reference: str) -> dict:
    if time_reference not in {"unresolved", "labview-system", "labview-utc"}:
        raise ValueError("time_reference must be unresolved, labview-system, or labview-utc")
    return {"representation": "LabVIEW decimal seconds since 1904-01-01",
            "time_reference": time_reference,
            "normalization_offset_seconds": None if time_reference == "unresolved" else 0,
            "clock_domain": "publisher_computer_system_clock",
            "synchronization_status": "unverified_not_GPS_corrected",
            "gps_correction_applied": False}


def _gps_time(text: str) -> int:
    import re
    match = re.fullmatch(r"(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?", text)
    if match is None:
        raise ValueError("Expected GGA HHMMSS.fraction")
    hour, minute, second = map(int, match.groups()[:3])
    if hour >= 24 or minute >= 60 or second >= 60:
        raise ValueError("Invalid GGA time of day")
    return (hour * 3600 + minute * 60 + second) * 1_000_000_000 + int((match[4] or "").ljust(9, "0"))


def _header_like(fields: tuple[str, ...]) -> bool:
    """A leading textual heading cannot become a compatible layout by width."""
    if not fields or not fields[0].strip() or not fields[0].strip()[0].isalpha():
        return False
    for field in fields[1:]:
        try:
            float(field)
            return False
        except ValueError:
            pass
    return True


def _scan(path: Path, source: Path, publisher_name: str, time_reference: str, *,
          profile_override=None, inherited_header: tuple[str, ...] | None = None) -> dict:
    name = path.relative_to(source).as_posix()
    counts = Counter({key: 0 for key in COUNT_KEYS})
    widths, headers, header_lines, examples = Counter(), [], [], []
    digest = hashlib.sha256()
    item = {"path": name, "bytes": path.stat().st_size, "publisher": path.relative_to(source).parent.as_posix(),
            "publisher_name": publisher_name, "classification": "telemetry", "profile_id": None,
            "stream_key": None, "counts": counts, "widths": widths, "headers": headers,
            "header_line_numbers": header_lines, "examples": examples, "errors": [], "warnings": [],
            "time_coverage": {"first_ns": None, "last_ns": None, "min_ns": None, "max_ns": None},
            "first_native_timestamp": None, "last_native_timestamp": None}
    previous, first_nonblank = None, True
    decimal_flow_evidence = False
    decimal_flow_witness = None
    observed_profiles = set()
    gps_run = None
    def end_gps_run():
        if gps_run is not None and gps_run["last"] - gps_run["first"] > FROZEN_GPS_THRESHOLD_NS:
            counts["gps_frozen_reference_rows"] += gps_run["rows"]
    try:
        for record in iter_source_records(path, hasher=digest):
            fields = record.fields
            # CSV empty cells are acquisition content. Only physical blank
            # framing can be omitted, matching the importer rather than the
            # older profiler's broader descriptive "blank" classification.
            if record.kind == "blank" and not record.raw_bytes.strip():
                counts["blanks"] += 1
                continue
            if record.kind == "header" or (first_nonblank and _header_like(fields)):
                counts["headers"] += 1
                if list(fields) not in headers:
                    if len(headers) < 10:
                        headers.append(list(fields))
                        header_lines.append(record.line_number)
                    else:
                        item["errors"].append("Too many distinct headings; review this source")
                first_nonblank = False
                continue
            first_nonblank = False
            counts["data" if record.kind == "data" else "nondata"] += 1
            counts["records"] += 1
            widths[len(fields)] += 1
            profile = (profile_override if len(fields) == len(profile_override.fieldnames) else None) if profile_override else profile_for_header(
                publisher_name, len(fields), tuple(tuple(header) for header in headers) or
                ((inherited_header,) if inherited_header is not None else ()))
            if publisher_name == "Flowmeter Publisher" and len(fields) == 3 and not profile_override:
                for position, token in enumerate(fields[1:], start=2):
                    try:
                        number = Decimal(token)
                        witness = number.is_finite() and (
                            number != number.to_integral_value() or any(char in token for char in ".eE"))
                        decimal_flow_evidence |= witness
                        if witness and decimal_flow_witness is None:
                            decimal_flow_witness = {"line": record.line_number,
                                                    "source_position": position, "native_token": token}
                    except InvalidOperation:
                        pass  # An invalid token remains an invalid field, not a new profile.
            try:
                native_ns = labview_ns(fields[0])
            except (ValueError, TypeError, IndexError):
                native_ns = None
                counts["missing_timestamps" if fields and fields[0] in {"", "NA", "NaN"} else "invalid_timestamps"] += 1
            event_ns = native_ns if time_reference != "unresolved" and profile is not None else None
            if event_ns is None:
                counts["untimed_records"] += 1
            else:
                coverage = item["time_coverage"]
                if coverage["first_ns"] is None:
                    coverage["first_ns"] = event_ns
                coverage["last_ns"] = event_ns
                coverage["min_ns"] = min(coverage["min_ns"], event_ns) if coverage["min_ns"] is not None else event_ns
                coverage["max_ns"] = max(coverage["max_ns"], event_ns) if coverage["max_ns"] is not None else event_ns
            if record.kind == "data":
                if item["first_native_timestamp"] is None:
                    item["first_native_timestamp"] = fields[0]
                item["last_native_timestamp"] = fields[0]
            if native_ns is not None:
                if previous is not None:
                    counts["backward_steps"] += int(native_ns < previous)
                    counts["duplicate_adjacent"] += int(native_ns == previous)
                previous = native_ns
            if profile is None:
                counts["schema_mismatch_rows"] += 1
                counts["rejected_records"] += 1
                if len(examples) < 5:
                    examples.append({"line": record.line_number, "diagnostic": "unrecognized_row_width", "width": len(fields)})
                continue
            observed_profiles.add(profile.id)
            valid = True
            for field, text in zip(profile.publisher.fields, fields[1:]):
                if text in profile.missing_values:
                    counts["missing_fields"] += 1
                    continue
                try:
                    _typed(text, field.value_type, list(profile.missing_values))
                except (ValueError, TypeError, OverflowError):
                    counts["invalid_fields"] += 1
                    if len(examples) < 5:
                        examples.append({"line": record.line_number, "diagnostic": "invalid_field", "field": field.name})
            if "received_checksum" in profile.fieldnames:
                if fields[-2].strip().casefold() != fields[-1].strip().casefold():
                    counts["integrity_failures"] += 1
                    valid = False
            counts["parsed_records" if valid else "rejected_records"] += 1
            if valid:
                counts["samples"] += len(profile.publisher.fields)
            if publisher_name == "GPS Publisher" and fields[1] == "GPGGA" and native_ns is not None:
                counts["gps_rows"] += 1
                try:
                    gps_time = _gps_time(fields[2])
                except ValueError:
                    counts["gps_invalid_times"] += 1
                    end_gps_run()
                    gps_run = None
                    continue
                if gps_run is None or gps_time != gps_run["time"] or native_ns < gps_run["last"]:
                    end_gps_run()
                    gps_run = {"time": gps_time, "first": native_ns, "last": native_ns, "rows": 1}
                else:
                    gps_run["last"] = native_ns
                    gps_run["rows"] += 1
        end_gps_run()
    except (UnicodeError, csv.Error, ValueError, InvalidOperation) as exc:
        item["errors"].append(f"Source scan failed: {exc}")
        # A parse error must not leave a partial-file digest labeled as full.
        item["sha256"] = digest_file(path)
    else:
        item["sha256"] = digest.hexdigest()
    # A full-file decimal-format witness selects the declared decimal profile. Run
    # its field diagnostics afresh so earlier integer-shaped rows and malformed
    # fields are all counted under one immutable parser definition.
    if decimal_flow_evidence and not profile_override:
        rescanned = _scan(path, source, publisher_name, time_reference, profile_override=DECIMAL_FLOWMETER)
        rescanned["profile_format_witness"] = decimal_flow_witness
        return rescanned
    effective_headers = tuple(tuple(header) for header in headers) or (
        (inherited_header,) if inherited_header is not None else ())
    candidates = {(profile_override if width == len(profile_override.fieldnames) else None)
                  if profile_override else profile_for_header(
                      publisher_name, width, effective_headers) for width in widths}
    if len(candidates) == 1 and None not in candidates:
        profile = candidates.pop()
    elif not widths:
        profile = profile_for_header(publisher_name, len(PUBLISHERS[publisher_name].fieldnames),
                                     effective_headers)
    else:
        profile = None
        item["errors"].append("Mixed or unsupported data widths require an explicit reviewed profile")
    if publisher_name == "Fluorometer 2 Publisher" and (
            len(observed_profiles) > 1 or counts["schema_mismatch_rows"] or profile is None or
            (observed_profiles and observed_profiles != {profile.id})):
        profile = None
        item["errors"].append("No unambiguous reviewed heading/profile context for every acquisition; same-width layouts cannot be guessed")
    expected = profile.expected_header if profile is not None else tuple(PUBLISHERS[publisher_name].header.split(","))
    if any(tuple(header) != expected for header in headers):
        item["errors"].append("Unreviewed publisher header; names cannot be inferred from data width")
    if profile is not None:
        item.update(profile_id=profile.id, stream_key=profile.stream_key,
                    semantic_status=profile.semantic_status,
                    framing={"physical_line_ordinals": True, "has_header": False,
                             "skip_blank_lines": True, "exact_headers": [list(profile.expected_header)]})
        if profile.id == DECIMAL_FLOWMETER.id:
            item["profile_evidence"] = "Full source scan contains finite decimal-form measurement tokens under the exact flowmeter heading"
    if counts["gps_frozen_reference_rows"]:
        item["warnings"].append("Frozen exported GGA time detected; preserve rows but do not use them as clock corrections")
    item["counts"] = dict(counts)
    item["widths"] = {str(width): count for width, count in sorted(widths.items())}
    return item


def report_binding(report: dict) -> str:
    """Digest immutable import choices and complete source accounting, not runtime."""
    return hashlib.sha256(_canonical({key: report.get(key) for key in (
        "format", "version", "source_root", "deployment_name", "time_reference", "clock", "retain_only",
        "files", "totals", "errors", "ready", "configuration_sha256", "gps_frozen_diagnostic_threshold_ns",
    )})).hexdigest()


def preflight_publishers(source_root: str | Path, time_reference: str = "unresolved", *,
                         retain_only: Iterable[str] = (), deployment_name: str | None = None) -> dict:
    """Scan all selected files and return a JSON-compatible bound import report."""
    raw_source = Path(source_root).expanduser()
    if raw_source.is_symlink():
        raise ValueError("Publisher source root cannot be a symlink")
    source = raw_source.resolve()
    if not source.is_dir():
        raise ValueError("Publisher source must be a directory")
    clock = _clock(time_reference)
    if isinstance(retain_only, (str, bytes)):
        raise ValueError("retain_only must be a sequence of relative paths")
    retained = sorted({_relative(str(path)) for path in retain_only})
    paths, errors = _paths(source)
    before = {path.relative_to(source).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns) for path in paths}
    missing = set(retained) - set(before)
    if missing:
        raise ValueError(f"Retention-only paths are absent or unsafe: {', '.join(sorted(missing))}")
    default_name = source.parent.name if source.name.casefold() == "publishers" else source.name
    report = {"format": "icyseas-publisher-preflight", "version": PREFLIGHT_VERSION,
              "source_root": str(source), "deployment_name": deployment_name or default_name,
              "time_reference": time_reference, "clock": clock, "retain_only": retained,
              "files": [], "errors": errors, "warnings": [], "ready": False,
              "gps_frozen_diagnostic_threshold_ns": FROZEN_GPS_THRESHOLD_NS}
    evidence: dict[tuple[str, tuple[str, ...]], list[dict]] = {}
    preceding_headers: dict[str, dict | None] = {}
    for path in paths:
        relative = path.relative_to(source).as_posix()
        publisher_name = path.parent.name
        if relative in retained or path.suffix.lower() != ".csv" or publisher_name in ANCILLARY_DIRECTORIES or path.name.startswith("."):
            reason = "explicit_retention_only" if relative in retained else "ancillary_source"
            item = {"path": relative, "bytes": path.stat().st_size, "sha256": digest_file(path),
                    "classification": "ancillary", "disposition": "retain_original", "reason": reason,
                    "publisher": None, "publisher_name": publisher_name, "profile_id": None, "stream_key": None}
        elif publisher_name in PUBLISHERS:
            directory = path.relative_to(source).parent.as_posix()
            context = preceding_headers.get(directory)
            item = _scan(path, source, publisher_name, time_reference,
                         inherited_header=tuple(context["header"]) if context is not None else None)
            if publisher_name == "Fluorometer 2 Publisher":
                if item["headers"]:
                    # Only a fully reviewed file can establish the context for
                    # following rolling chunks. A conflicting heading clears it.
                    preceding_headers[directory] = (
                        {"path": relative, "line": item["header_line_numbers"][0],
                         "header": list(get_profile(item["profile_id"]).expected_header),
                         "profile_id": item["profile_id"]}
                        if item.get("profile_id") and not item["errors"] else None)
                elif context is not None and not item["errors"]:
                    item["header_selection"] = {
                        "policy": "nearest_preceding_reviewed_heading_in_lexical_path_order",
                        "context": context,
                    }
                else:
                    preceding_headers[directory] = None
            for header, line in zip(item["headers"], item["header_line_numbers"]):
                if item.get("profile_id") and tuple(header) == get_profile(item["profile_id"]).expected_header:
                    evidence.setdefault((item["publisher"], tuple(header)), []).append({"path": relative, "line": line})
        else:
            item = {"path": relative, "bytes": path.stat().st_size, "sha256": digest_file(path),
                    "classification": "unresolved", "disposition": "blocked", "publisher": None,
                    "publisher_name": publisher_name, "profile_id": None, "stream_key": None,
                    "errors": ["Unknown publisher CSV; select an explicit reviewed profile or retain-only disposition"]}
        if (publisher_name == "Fluorometer 2 Publisher" and item["classification"] == "ancillary" and
                path.suffix.lower() == ".csv" and not path.name.startswith(".")):
            # An explicitly uninterpreted intervening CSV might change schema;
            # require another reviewed heading before continuing its rollovers.
            preceding_headers[path.relative_to(source).parent.as_posix()] = None
        report["files"].append(item)
    for item in report["files"]:
        if item["classification"] == "telemetry":
            expected_header = get_profile(item["profile_id"]).expected_header if item.get("profile_id") else ()
            item["header_evidence"] = (
                [{"path": item["header_selection"]["context"]["path"],
                  "line": item["header_selection"]["context"]["line"]}]
                if item.get("header_selection") else evidence.get((item["publisher"], expected_header), []))
            if not item["header_evidence"]:
                item["errors"].append("No exact verified publisher heading in this directory; headerless data need explicit schema evidence")
            item["disposition"] = "ingest_and_retain_original" if not item["errors"] else "blocked"
            if item["errors"]:
                item["classification"] = "unresolved"
            if item.get("semantic_status") == "positional_fields_unresolved":
                report["warnings"].append(f"{item['path']}: positional publisher fields remain scientifically unidentified")
        report["errors"].extend(f"{item['path']}: {error}" for error in item.get("errors", []))
        report["warnings"].extend(f"{item['path']}: {warning}" for warning in item.get("warnings", []))
    after_paths, after_errors = _paths(source)
    after = {path.relative_to(source).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns) for path in after_paths}
    report["source_unchanged_during_scan"] = before == after and not after_errors
    if not report["source_unchanged_during_scan"]:
        report["errors"].append("Source membership, size, timestamp or path safety changed during preflight")
    totals = Counter({key: 0 for key in COUNT_KEYS})
    totals.update(files=len(report["files"]), bytes=sum(item["bytes"] for item in report["files"]))
    for item in report["files"]:
        totals[item["classification"] + "_files"] += 1
        totals.update(item.get("counts", {}))
    report["totals"] = dict(totals)
    try:
        report["configuration"] = build_configuration(report)
    except ValueError:
        report["configuration"] = None
        report["errors"].append("No supported telemetry profiles selected")
    report["configuration_sha256"] = hashlib.sha256(report["configuration"].encode()).hexdigest() if report["configuration"] else None
    report["ready"] = not report["errors"]
    report["binding_sha256"] = report_binding(report)
    return report


def verify_preflight(report: dict, source_root: str | Path) -> None:
    """Validate a persisted report's binding, canonical profiles and source hashes.

    Digests detect changed inputs and accidental report edits; they are not an
    authenticated scientific approval mechanism for adversarial rewritten data.
    """
    source = Path(source_root).expanduser().resolve()
    if report.get("format") != "icyseas-publisher-preflight" or report.get("version") != PREFLIGHT_VERSION:
        raise ValueError("Unsupported publisher preflight format/version")
    if str(source) != report.get("source_root"):
        raise ValueError("Preflight source root differs")
    if report_binding(report) != report.get("binding_sha256"):
        raise ValueError("Preflight import binding changed")
    if report.get("clock") != _clock(report["time_reference"]):
        raise ValueError("Preflight clock interpretation changed")
    paths, errors = _paths(source)
    if errors:
        raise ValueError(errors[0])
    actual = {path.relative_to(source).as_posix(): path for path in paths}
    files = report["files"]
    expected = {_relative(item["path"]) for item in files}
    if len(expected) != len(files) or set(actual) != expected:
        raise ValueError("Source file membership differs from preflight")
    # Derive context from the original bound file/header declarations. This
    # verifies correct saved reports without requiring newer optional evidence
    # fields or rewriting their binding/configuration.
    contexts = {}
    for item in sorted(files, key=lambda entry: entry["path"]):
        if item.get("publisher_name") != "Fluorometer 2 Publisher":
            continue
        directory = PurePosixPath(item["path"]).parent.as_posix()
        if item["classification"] != "telemetry":
            if PurePosixPath(item["path"]).suffix.lower() == ".csv" and not PurePosixPath(item["path"]).name.startswith("."):
                contexts[directory] = None
            continue
        if item["headers"]:
            context = profile_for_header(item["publisher_name"], 7,
                                         tuple(tuple(header) for header in item["headers"]))
            if context is None or context.id != item["profile_id"]:
                raise ValueError(f"Noncanonical publisher heading context: {item['path']}")
            contexts[directory] = context.id
        elif contexts.get(directory) != item["profile_id"]:
            raise ValueError(f"No matching preceding reviewed publisher heading: {item['path']}")
    for item in files:
        path = actual[item["path"]]
        if path.stat().st_size != item["bytes"] or digest_file(path) != item["sha256"]:
            raise ValueError(f"Source changed since preflight: {item['path']}")
        if item["classification"] == "telemetry":
            profile = get_profile(item["profile_id"])
            if (item["publisher_name"] != profile.source_publisher_name or
                    item["stream_key"] != profile.stream_key or
                    any(tuple(header) != profile.expected_header for header in item["headers"]) or
                    any(int(width) != len(profile.fieldnames) for width in item["widths"]) or
                    item["framing"]["exact_headers"] != [list(profile.expected_header)]):
                raise ValueError(f"Noncanonical publisher profile binding: {item['path']}")
    configuration = build_configuration(report)
    if configuration != report.get("configuration") or hashlib.sha256(configuration.encode()).hexdigest() != report.get("configuration_sha256"):
        raise ValueError("Preflight configuration changed")
    if not report.get("ready") or report.get("errors"):
        raise ValueError("Publisher preflight contains blocking issues")


def summarize_preflight(report: dict) -> str:
    totals = report["totals"]
    return (f"Publisher preflight {'READY' if report['ready'] else 'BLOCKED'}: "
            f"{totals['files']:,} files, {totals['records']:,} records; "
            f"{totals['parsed_records']:,} parsed, {totals['rejected_records']:,} retained rejected, "
            f"{totals['untimed_records']:,} untimed. "
            "System clock synchronization is unverified; no GPS correction applied.")
