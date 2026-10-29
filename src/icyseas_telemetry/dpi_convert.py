"""Reproducible, read-only conversion of verified DPI publisher CSV exports.

Run with --help. This module is an adapter for publisher exports, not a hardware
protocol decoder. It retains originals and refuses unreviewed publisher schemas.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import itertools
import json
import math
from pathlib import Path
import shutil
import struct
import sys
import time
from typing import Any, Iterator

from . import Archive, storage
from .dpi_profile import iter_source_records, profile_source
from .dpi_registry import PUBLISHERS, build_configuration
from .timeutil import labview_ns, format_ns


def _json_write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _field_hash(digest, key: str, value: Any, kind: str, qc: int = 2) -> None:
    """Length-delimited canonical values, independent of SQLite serialization."""
    label = (key + "\0" + kind).encode()
    digest.update(struct.pack("<I", len(label)) + label)
    if value is None:
        content = b"N"
    elif kind == "text":
        content = b"T" + value.encode("utf-8")
    elif kind.startswith(("int", "uint")):
        content = b"I" + str(value).encode("ascii")
    else:
        content = b"F" + struct.pack("<d", value)
    digest.update(struct.pack("<I", len(content)) + content + bytes([qc]))


def _timestamp_hash(digest, native: str | None, event: int | None) -> None:
    content = json.dumps(native, ensure_ascii=False, allow_nan=False).encode("utf-8")
    digest.update(struct.pack("<I", len(content)) + content)
    digest.update(b"N" if event is None else b"T" + struct.pack("<q", event))


def _native_value(text: str, kind: str):
    if text in ("", "NA", "NaN"):
        return None
    if kind == "text":
        return text
    if kind.startswith(("int", "uint")):
        try:
            value = int(text)
            unsigned = kind.startswith("uint")
            bits = int(kind[4:] if unsigned else kind[3:])
            lower, upper = (0, 2**bits - 1) if unsigned else (-2**(bits-1), 2**(bits-1)-1)
            return value if lower <= value <= upper else None
        except ValueError:
            return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _source_files(inventory: dict, publisher: str) -> list[dict]:
    return sorted((file for file in inventory["files"] if file.get("publisher") == publisher), key=lambda f: f["path"])


def _assert_mappings(inventory: dict) -> None:
    """Fail before writing scientific data when a publisher/header is unknown."""
    for file in inventory["files"]:
        directory = file.get("publisher")
        if not directory:
            continue
        if directory not in PUBLISHERS:
            raise ValueError(f"Unmapped publisher: {directory}; retain and review its schema before conversion")
        publisher = PUBLISHERS[directory]
        expected_header = tuple(publisher.header.split(","))
        for header in file.get("headers", []):
            if tuple(header) != expected_header:
                raise ValueError(f"Unreviewed header/schema in {file['path']}: {header}")
        widths = {int(width) for width in file.get("data_column_counts", {})}
        if widths and widths != {len(publisher.fieldnames)}:
            raise ValueError(f"Unreviewed data column count in {file['path']}: {widths}")


def convert(source: str | Path, output: str | Path, *, time_reference: str = "unresolved",
            batch_size: int = 1000, profile: bool = True) -> dict:
    """Convert every known data row, preserving headers/blanks in retained files.

    Output is an assessment directory containing archive/, instruments.toml,
    inventory/timing/schemas JSON, and conversion reconciliation evidence.
    Explicit labview-utc normalizes the identified 1904 epoch without correcting
    the source clock. Default unresolved leaves event time unavailable.
    """
    source, output = Path(source).resolve(), Path(output).resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError("Output must be separate from the read-only source directory")
    if batch_size < 1 or batch_size > 10000:
        raise ValueError("batch_size must be 1..10000")
    if time_reference not in ("unresolved", "labview-utc"):
        raise ValueError("time_reference must be unresolved or labview-utc")
    output.mkdir(parents=True, exist_ok=True)
    if (output / "archive").exists():
        raise ValueError("Output archive already exists; use a fresh assessment directory")
    if profile:
        profile_source(source, output)
    inventory = json.loads((output / "inventory.json").read_text())
    if Path(inventory["source_root"]).resolve() != source:
        raise ValueError("Inventory source root differs; rerun profiling")
    _assert_mappings(inventory)
    offset = 0 if time_reference == "labview-utc" else None
    directories = {file["publisher"] for file in inventory["files"] if file.get("publisher")}
    configuration = build_configuration(source.name, labview_utc_offset_seconds=offset, publisher_directories=directories)
    config_path = output / "instruments.toml"
    config_path.write_text(configuration)
    archive = Archive.create(output / "archive", config_path)
    began = time.monotonic()
    accounting = {"source_files": [], "time_reference": time_reference, "batch_size": batch_size,
                  "excluded_metadata": [f["path"] for f in inventory["files"] if not f.get("publisher")],
                  "archive": "archive", "status": "conversion_in_progress"}
    total = 0
    telemetry_files = sum(bool(f.get("publisher")) for f in inventory["files"])
    with archive.writer() as writer:
        for directory, publisher in PUBLISHERS.items():
            for file in _source_files(inventory, directory):
                path = storage.safe_path(source, file["path"])
                retained = f"sources/{file['sha256']}-{path.name}"
                target = storage.safe_path(archive.root, retained)
                shutil.copyfile(path, target)
                if storage.digest_file(target) != file["sha256"]:
                    raise ValueError(f"Source changed since inventory: {file['path']}")
                counts = Counter()
                hasher = hashlib.sha256()
                iterator = iter_source_records(path, hasher=hasher)
                while chunk := list(itertools.islice(iterator, batch_size)):
                    with writer.batch():
                        for record in chunk:
                            counts[record.kind] += 1
                            if record.kind in ("blank", "header"):
                                continue
                            writer.append(publisher.stream_key, record.raw_bytes, provenance={
                                "source_relative_path": file["path"], "source_name": path.name,
                                "sha256": file["sha256"], "ordinal": record.line_number,
                                "retained_path": retained, "mapping": "dpi-publisher-csv-v1"})
                            total += 1
                if hasher.hexdigest() != file["sha256"]:
                    raise ValueError(f"Source changed during conversion: {file['path']}")
                accounting["source_files"].append({"path": file["path"], "sha256": file["sha256"],
                    "retained_path": retained, "imported_records": counts["data"] + counts["nondata"],
                    "headers_retained_not_observations": counts["header"], "blanks_retained_not_observations": counts["blank"]})
                if len(accounting["source_files"]) % 25 == 0:
                    print(f"Imported {len(accounting['source_files'])}/{telemetry_files} files; {total:,} records; {time.monotonic()-began:.1f}s", file=sys.stderr, flush=True)
            print(f"Finished {directory}: {total:,} total records", file=sys.stderr, flush=True)
        writer.seal()
    accounting.update(status="converted_pending_reconciliation", imported_records=total,
                      conversion_seconds=round(time.monotonic() - began, 3))
    _json_write(output / "conversion.json", accounting)
    return accounting


def reconcile(source: str | Path, output: str | Path, *, validate: bool = True) -> dict:
    """Independently compare source payloads, typed values and timestamps.

    Memory holds only one source record or SQLite row at a time. Comparisons
    cover all records and every channel, not a statistical sample. No corrected
    or derived physical values are inferred from undocumented quantities.
    """
    source, output = Path(source).resolve(), Path(output).resolve()
    inventory = json.loads((output / "inventory.json").read_text())
    conversion = json.loads((output / "conversion.json").read_text())
    archive = Archive.open(output / "archive")
    offset = 0 if conversion["time_reference"] == "labview-utc" else None
    results = {"streams": {}, "errors": [], "source_files_verified": 0,
               "full_record_reconciliation": True, "clock_accuracy_verified": False}
    expected_paths = {file["path"] for file in inventory["files"]}
    observed_paths = {str(path.relative_to(source)) for path in source.rglob("*") if path.is_file()}
    if expected_paths != observed_paths:
        results["errors"].append("Source file membership changed since inventory")
    results["metadata_files_verified"] = 0
    for file in inventory["files"]:
        if not file.get("publisher"):
            if storage.digest_file(storage.safe_path(source, file["path"])) != file["sha256"]:
                results["errors"].append(f"Excluded metadata source hash changed: {file['path']}")
            results["metadata_files_verified"] += 1
    expected_count = 0
    for directory, publisher in PUBLISHERS.items():
        if not _source_files(inventory, directory):
            continue
        expected_payload, expected_time, expected_samples = (hashlib.sha256() for _ in range(3))
        actual_payload, actual_time, actual_samples = (hashlib.sha256() for _ in range(3))
        expected_provenance, actual_provenance = hashlib.sha256(), hashlib.sha256()
        source_count = sample_count = actual_count = actual_sample_count = 0
        expected_min = expected_max = actual_min = actual_max = None
        for file in _source_files(inventory, directory):
            hasher = hashlib.sha256()
            for record in iter_source_records(storage.safe_path(source, file["path"]), hasher=hasher):
                if record.kind in ("blank", "header"):
                    continue
                source_count += 1
                _field_hash(expected_provenance, "source", f"{file['path']}\0{record.line_number}\0{file['sha256']}", "text")
                # Length delimiting distinguishes record boundaries as well as
                # the complete concatenated payload bytes.
                expected_payload.update(struct.pack("<I", len(record.raw_bytes)) + record.raw_bytes)
                framing_ok = len(record.fields) == len(publisher.fieldnames)
                native = record.fields[0] if framing_ok and record.fields[0] not in ("", "NA", "NaN") else None
                try:
                    event = labview_ns(native, offset) if native is not None and offset is not None else None
                except ValueError:
                    event = None
                _timestamp_hash(expected_time, native, event)
                if event is not None:
                    expected_min = event if expected_min is None else min(expected_min, event)
                    expected_max = event if expected_max is None else max(expected_max, event)
                fields = dict(zip(publisher.fieldnames, record.fields))
                if not framing_ok:
                    continue
                # Source-level equality check is independent of parser results.
                integrity_ok = "received_checksum" not in fields or fields["received_checksum"].strip().casefold() == fields["computed_checksum"].strip().casefold()
                if not integrity_ok:
                    continue
                for field in publisher.fields:
                    value = _native_value(fields[field.name], field.value_type)
                    _field_hash(expected_samples, f"{source_count}:{publisher.key}.{field.name}", value, field.value_type, 9 if value is None else 2)
                    sample_count += 1
            if hasher.hexdigest() != file["sha256"]:
                results["errors"].append(f"Original source hash changed: {file['path']}")
            retained = storage.safe_path(archive.root, f"sources/{file['sha256']}-{Path(file['path']).name}")
            if storage.digest_file(retained) != file["sha256"]:
                results["errors"].append(f"Retained source hash mismatch: {file['path']}")
            results["source_files_verified"] += 1
        paths = [p for p in storage.segment_paths(archive.root) if p.parent.name == publisher.stream_key]
        for path in paths:
            with storage.connect_read(path) as db:
                for row in db.execute("SELECT native_payload,event_time_ns,source_timestamp,source_provenance FROM records ORDER BY acquisition_number"):
                    actual_count += 1
                    payload = row["native_payload"]
                    actual_payload.update(struct.pack("<I", len(payload)) + payload)
                    _timestamp_hash(actual_time, json.loads(row["source_timestamp"]), row["event_time_ns"])
                    provenance = json.loads(row["source_provenance"])
                    _field_hash(actual_provenance, "source", f"{provenance.get('source_relative_path')}\0{provenance.get('ordinal')}\0{provenance.get('sha256')}", "text")
                    if not provenance.get("source_relative_path", "").startswith(directory + "/") or provenance.get("ordinal", 0) < 1:
                        results["errors"].append(f"Invalid source provenance in {path.name}")
                    event = row["event_time_ns"]
                    if event is not None:
                        actual_min = event if actual_min is None else min(actual_min, event)
                        actual_max = event if actual_max is None else max(actual_max, event)
                for row in db.execute("SELECT s.*,r.acquisition_number FROM samples s JOIN records r USING(record_id) ORDER BY s.sample_id"):
                    actual_sample_count += 1
                    item = dict(row)
                    value = storage.decode_value(item)
                    native_value = storage.decode_value(item, "native")
                    if value != native_value or row["calibration_revision"] is not None:
                        results["errors"].append(f"Unexpected transform in {path.name}/{row['sample_id']}")
                    _field_hash(actual_samples, f"{row['acquisition_number']}:{row['channel_key']}", value, row["value_type"], row["qc"])
        checks = {"record_count": source_count == actual_count,
                  "sample_count": sample_count == actual_sample_count,
                  "payload_bytes_and_order": expected_payload.digest() == actual_payload.digest(),
                  "native_and_normalized_timestamps": expected_time.digest() == actual_time.digest(),
                  "source_file_hash_and_ordinal": expected_provenance.digest() == actual_provenance.digest(),
                  "every_typed_value_channel_and_qc": expected_samples.digest() == actual_samples.digest(),
                  "coverage": (expected_min, expected_max) == (actual_min, actual_max)}
        results["streams"][publisher.stream_key] = {"records": actual_count, "samples": actual_sample_count,
            "min_event_time_ns": actual_min, "max_event_time_ns": actual_max,
            "checks": checks, "source_payload_sha256": expected_payload.hexdigest(),
            "archive_payload_sha256": actual_payload.hexdigest(), "typed_values_sha256": actual_samples.hexdigest()}
        for check, success in checks.items():
            if not success:
                results["errors"].append(f"{publisher.stream_key}: {check} failed")
        expected_count += source_count
        print(f"Reconciled {publisher.stream_key}: {actual_count:,} records / {actual_sample_count:,} samples", file=sys.stderr, flush=True)
    if expected_count != conversion["imported_records"]:
        results["errors"].append("Conversion accounting total differs from complete source scan")
    results["archive_validation"] = archive.validate() if validate else {"valid": None, "note": "not requested"}
    if validate and not results["archive_validation"]["valid"]:
        results["errors"].extend(results["archive_validation"]["errors"])
    results["passed"] = not results["errors"]
    results["records"] = sum(s["records"] for s in results["streams"].values())
    results["samples"] = sum(s["samples"] for s in results["streams"].values())
    conversion["status"] = "reconciled" if results["passed"] else "reconciliation_failed"
    _json_write(output / "conversion.json", conversion)
    _json_write(output / "reconciliation.json", results)
    _write_report(output, results, conversion)
    return results


def _write_report(output: Path, results: dict, conversion: dict) -> None:
    rows = ["# Validation report", "", f"Full source reconciliation: **{'PASSED' if results['passed'] else 'FAILED'}**.", "",
            f"Compared all {results['records']:,} data records and {results['samples']:,} typed samples across {len(results['streams'])} publisher streams.",
            "Raw record bytes, order, timestamps, values, channel identities and QC flags were compared through length-delimited SHA-256 digests from independent source and archive scans.",
            "Native quantities are copied without scientific calibration; no undocumented coefficients, unit conversions, or clock bias correction were applied.", "",
            f"Time interpretation: `{conversion['time_reference']}`. LabVIEW epoch normalization is explicit when selected; clock accuracy and image synchronization are not established. See timing.json for any available independent clock comparisons.", "",
            "| Stream | Records | Samples | Reconciliation |", "|---|---:|---:|---|"]
    for stream, data in results["streams"].items():
        rows.append(f"| {stream} | {data['records']:,} | {data['samples']:,} | {'pass' if all(data['checks'].values()) else 'FAIL'} |")
    headers = sum(f["headers_retained_not_observations"] for f in conversion["source_files"])
    blanks = sum(f["blanks_retained_not_observations"] for f in conversion["source_files"])
    retention = "Every retained original passed its source hash comparison" if results["passed"] else "Retention and record reconciliation must not be accepted while failures remain"
    rows += ["", f"{len(conversion['source_files'])} telemetry originals were copied, including headers and blank lines. {retention}. The {headers} headers and {blanks} blank records are intentionally not scientific observations. Nontelemetry metadata exclusions are listed in conversion.json.",
             "", "## Errors", "", *(results["errors"] or ["None."]), "", "## Scope and unresolved science", "",
             "The exported publisher CSVs are the native sources available here; original hardware binary frames and complete NMEA sentences are absent. Manufacturer, model, serial, calibration certificates, most units, scientific QC thresholds, and image timestamps are unavailable. UUIDs are reproducible publisher placeholders, not verified physical-device identities.",
             "Scientific QC is explicitly not evaluated (flag 2); missing values receive 9. Exported received/computed checksums are compared for equality, not recomputed from unavailable frames. Interpolation is exact-only pending domain review. Requests for calibrated temperature or validated 1 Hz resampling cannot yet be scientifically supported.",
             "", "Machine evidence: `inventory.json`, `schemas.json`, `timing.json`, `conversion.json`, `reconciliation.json`. General archive validation is included in reconciliation.json.", ""]
    (output / "VALIDATION_REPORT.md").write_text("\n".join(rows))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--time-reference", choices=["unresolved", "labview-utc"], default="unresolved")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--reuse-profile", action="store_true", help="Use existing inventory; every imported file hash is still verified")
    parser.add_argument("--reconcile-only", action="store_true")
    parser.add_argument("--skip-reconcile", action="store_true", help="Do not claim completed conversion until reconciliation passes")
    args = parser.parse_args(argv)
    try:
        if not args.reconcile_only:
            convert(args.source, args.output, time_reference=args.time_reference, batch_size=args.batch_size, profile=not args.reuse_profile)
        if not args.skip_reconcile:
            result = reconcile(args.source, args.output)
            print(json.dumps({"passed": result["passed"], "records": result["records"], "samples": result["samples"], "errors": result["errors"]}, indent=2))
            return 0 if result["passed"] else 1
        return 0
    except (ValueError, OSError, KeyError) as exc:
        print(f"DPI conversion: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
