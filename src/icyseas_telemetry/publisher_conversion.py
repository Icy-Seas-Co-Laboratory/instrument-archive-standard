"""Preflight-bound publisher builds and independent, streaming reconciliation.

The source clock is never GPS corrected here. A completed build establishes
preservation and declared interpretation, not scientific acceptance.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import time
from typing import Any, Callable
from uuid import uuid4

from . import Archive, storage
from .dpi_convert import _field_hash, _native_value, _timestamp_hash
from .dpi_profile import iter_source_records
from .config import parse_config
from .parsers import make_parser

EPOCH_SECONDS = (datetime(1970, 1, 1) - datetime(1904, 1, 1)).days * 86400


class _PublisherBuildLock:
    """Own a whole assessment, including phases without an archive writer.

    The persistent lock file sits beside the destination so a fresh archive
    destination remains empty. The OS releases ownership on close or death;
    deleting this file would allow contenders to lock a different inode.
    """
    def __init__(self, output: Path):
        output.parent.mkdir(parents=True, exist_ok=True)
        path = output.with_name("." + output.name + ".publisher-build.lock")
        if path.is_symlink():
            raise ValueError("Publisher build lock must not be a symlink")
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        self.file = os.fdopen(descriptor, "r+b")
        try:
            if not stat.S_ISREG(os.fstat(self.file.fileno()).st_mode):
                raise ValueError("Publisher build lock must be an ordinary file")
            if os.name == "nt":
                import msvcrt
                if os.fstat(self.file.fileno()).st_size == 0:
                    self.file.write(b"0")
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException as exc:
            self.file.close()
            if isinstance(exc, OSError):
                raise ValueError("Publisher build is already running for this destination") from exc
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()


def _write(path: Path, data: Any) -> None:
    temporary = path.with_name(path.name + ".tmp")
    if path.is_symlink() or temporary.is_symlink():
        raise ValueError("Publisher build state must not use symlinks")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _separate(source: Path, output: Path) -> None:
    if source == output or source in output.parents or output in source.parents:
        raise ValueError("Output must be separate from the read-only source directory")


def _clock_mode(mode: str | None) -> str:
    if mode in {"labview-system", "labview-utc"}:
        return "labview-system"
    if mode in {None, "unresolved"}:
        return "unresolved"
    raise ValueError("time_reference must be unresolved, labview-system, or labview-utc")


def _source_ns(token: str) -> int:
    """An integer-arithmetic oracle independent of the production time parser."""
    try:
        value = Decimal(token)
    except InvalidOperation as exc:
        raise ValueError("Invalid native timestamp") from exc
    if not value.is_finite():
        raise ValueError("Nonfinite native timestamp")
    sign, digits, exponent = value.as_tuple()
    scale = exponent + 9
    coefficient = int("".join(map(str, digits)))
    if coefficient == 0:
        native_ns = 0
    elif scale >= 0:
        if len(digits) + scale > 20:
            raise ValueError("Timestamp outside supported range")
        native_ns = coefficient * 10**scale
    else:
        places = -scale
        if places > len(digits):
            raise ValueError("Sub-nanosecond native timestamp")
        native_ns, remainder = divmod(coefficient, 10**places)
        if remainder:
            raise ValueError("Sub-nanosecond native timestamp")
    if sign:
        native_ns = -native_ns
    result = native_ns - EPOCH_SECONDS * 1_000_000_000
    if not -(2**63) <= result < 2**63:
        raise ValueError("Timestamp outside supported range")
    return result


def _load_report(value: dict | str | Path) -> dict:
    return json.loads(Path(value).read_text()) if isinstance(value, (str, Path)) else value


def _verified_report(source: Path, report: dict) -> None:
    """Validate immutable binding and source bytes without another field scan."""
    from .publisher_preflight import verify_preflight
    result = verify_preflight(report, source)
    if result is False:
        raise ValueError("Preflight no longer matches source/configuration")
    if isinstance(result, dict) and not result.get("valid", result.get("ready", True)):
        raise ValueError("Preflight no longer matches source/configuration: " + "; ".join(result.get("errors", [])))


def publisher_status(output: str | Path) -> dict:
    root = Path(output).resolve()
    result = json.loads((root / "state.json").read_text())
    journal = root / "import.json"
    if journal.exists():
        result["import"] = json.loads(journal.read_text())
    if result.get("status") not in {"complete", "failed", "interrupted"} and result.get("owner_pid"):
        try:
            os.kill(result["owner_pid"], 0)
        except ProcessLookupError:
            result.update(status="interrupted", owner_process_present=False,
                          recovery_note="Build owner process no longer exists; persisted phase is retained")
        except PermissionError:
            result["owner_process_present"] = True
        except OSError:
            result["owner_process_present"] = None
        else:
            result["owner_process_present"] = True
    return result


def _open_build_archive(output: Path, configuration_path: Path) -> Archive:
    """Publish an initialized empty archive atomically before any record writes."""
    archive_path = output / "archive"
    if archive_path.exists():
        return Archive.open(archive_path)
    pending = output / ".archive-initializing"
    if pending.is_symlink():
        raise ValueError("Unsafe symlink in interrupted archive initialization")
    if pending.exists():
        # Preserve interrupted initialization bytes; never remove a scientific
        # segment or an unfamiliar file under the guise of setup recovery.
        permitted = {"instruments.toml", "format.json", "catalog.sqlite", "catalog.sqlite-journal",
                     "catalog.sqlite-wal", "catalog.sqlite-shm", ".writer.lock"}
        configuration = configuration_path.read_bytes()
        revision = hashlib.sha256(configuration).hexdigest() + ".toml"
        for path in pending.rglob("*"):
            if path.is_symlink():
                raise ValueError("Unsafe symlink in interrupted archive initialization")
            if not path.is_file():
                continue
            relative = path.relative_to(pending).as_posix()
            if relative not in permitted and relative != "revisions/" + revision:
                raise ValueError("Unrecognized data in interrupted archive initialization; preserve for manual inspection")
        initial_config = pending / "instruments.toml"
        if initial_config.exists() and not configuration.startswith(initial_config.read_bytes()):
            raise ValueError("Interrupted initialization configuration differs from bound configuration")
        pending.rename(output / (".archive-initialization-recovery-" + uuid4().hex))
    Archive.create(pending, configuration_path, storage_layout="compact")
    pending.rename(archive_path)
    return Archive.open(archive_path)


def _archive_files(root: Path) -> dict[str, str]:
    """Bind completed immutable bytes while allowing disposable index rebuilds."""
    ignored = {"catalog.sqlite", "catalog.sqlite-wal", "catalog.sqlite-shm", ".writer.lock"}
    return {path.relative_to(root).as_posix(): storage.digest_file(
                storage.safe_path(root, path.relative_to(root).as_posix()))
            for path in sorted(root.rglob("*")) if path.is_file()
            and path.relative_to(root).as_posix() not in ignored}


def _retain_sources(source: Path, archive: Archive, report: dict) -> None:
    files = []
    for item in report["files"]:
        original = storage.safe_path(source, item["path"])
        retained = f"sources/{item['sha256']}-{original.name}"
        destination = storage.safe_path(archive.root, retained)
        if not destination.exists():
            temporary = destination.with_name(destination.name + ".pending")
            shutil.copyfile(original, temporary)
            if storage.digest_file(temporary) != item["sha256"]:
                raise ValueError("Source changed during retention: " + item["path"])
            temporary.replace(destination)
        if storage.digest_file(original) != item["sha256"] or storage.digest_file(destination) != item["sha256"]:
            raise ValueError("Original or retained source hash changed: " + item["path"])
        files.append({"original_relative_path": item["path"], "retained_path": retained,
                      "bytes": item["bytes"], "sha256": item["sha256"]})
    _write(archive.root / "sources_manifest.json", {"version": 1, "files": files})


def build_publishers(source: str | Path, output: str | Path, *,
                     time_reference: str | None = None, resume: bool = False,
                     batch_size: int = 1000, retain_only=(),
                     preflight: dict | str | Path | None = None,
                     callback: Callable[[dict], None] | None = None) -> dict:
    """Exclusively build or resume an assessment through final reconciliation."""
    raw_source = Path(source).expanduser()
    if raw_source.is_symlink():
        raise ValueError("Publisher source root cannot be a symlink")
    destination = Path(output).expanduser().resolve()
    _separate(raw_source.resolve(), destination)
    with _PublisherBuildLock(destination):
        return _build_publishers(raw_source, destination, time_reference=time_reference, resume=resume,
                                 batch_size=batch_size, retain_only=retain_only,
                                 preflight=preflight, callback=callback)


def _build_publishers(source: str | Path, output: str | Path, *,
                      time_reference: str | None = None, resume: bool = False,
                      batch_size: int = 1000, retain_only=(),
                      preflight: dict | str | Path | None = None,
                      callback: Callable[[dict], None] | None = None) -> dict:
    """Build implementation called only while the assessment lock is held."""
    from .publisher_preflight import preflight_publishers
    from .import_service import ImportSource, import_files

    raw_source = Path(source).expanduser()
    if raw_source.is_symlink():
        raise ValueError("Publisher source root cannot be a symlink")
    source, output = raw_source.resolve(), Path(output).expanduser().resolve()
    _separate(source, output)
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or not 1 <= batch_size <= 10000:
        raise ValueError("batch_size must be 1..10000")
    if resume:
        if not (output / "state.json").is_file():
            raise ValueError("Resume requires an existing publisher build")
        previous = json.loads((output / "state.json").read_text())
        saved_report = json.loads((output / "preflight.json").read_text())
        report = _load_report(preflight) if preflight is not None else saved_report
        if _clock_mode(time_reference if time_reference is not None else saved_report["time_reference"]) != _clock_mode(saved_report["time_reference"]):
            raise ValueError("Clock interpretation changed; cannot resume")
        if retain_only and sorted(retain_only) != sorted(saved_report.get("retain_only", [])):
            raise ValueError("Retention classification changed; cannot resume")
        if report["binding_sha256"] != previous["binding_sha256"]:
            raise ValueError("Preflight binding changed; cannot resume")
    else:
        if output.exists() and any(output.iterdir()):
            raise ValueError("Publisher build output must be new and empty; use --resume for an interrupted build")
        report = _load_report(preflight) if preflight is not None else preflight_publishers(
            source, time_reference=time_reference or "unresolved", retain_only=retain_only)
        if time_reference is not None and _clock_mode(time_reference) != _clock_mode(report["time_reference"]):
            raise ValueError("Preflight clock interpretation differs from requested interpretation")
        if retain_only and sorted(retain_only) != sorted(report.get("retain_only", [])):
            raise ValueError("Preflight retention classification differs from requested selection")
        previous = {}
    _verified_report(source, report)
    output.mkdir(parents=True, exist_ok=True)
    _write(output / "preflight.json", report)
    state = {"version": 1, "status": "preflight", "phase": "preflight",
             "binding_sha256": report["binding_sha256"], "time_reference": report["time_reference"],
             "gps_correction_applied": False, "scientific_acceptance": "not_evaluated",
             "owner_pid": os.getpid(), "run_id": uuid4().hex,
             "totals": report["totals"], "record_count": previous.get("record_count", 0)}

    def phase(name: str, **values) -> None:
        state.update(status=name, phase=name, **values)
        _write(output / "state.json", state)
        if callback:
            callback(dict(state))

    if not report["ready"]:
        phase("failed", errors=report["errors"])
        raise ValueError("Publisher preflight blocked import; see preflight.json: " + "; ".join(report["errors"][:5]))
    configuration = report["configuration"].encode("utf-8")
    configuration_path = output / "instruments.toml"
    if configuration_path.is_symlink():
        raise ValueError("Frozen build configuration cannot be a symlink")
    if resume and configuration_path.exists() and configuration_path.read_bytes() != configuration:
        raise ValueError("Frozen build configuration changed; cannot resume")
    archive_path = output / "archive"
    if resume and previous.get("status") == "complete" and not archive_path.is_dir():
        raise ValueError("Completed archive is missing; cannot report a completed resume")
    if resume and previous.get("status") == "complete":
        if _archive_files(archive_path) != previous.get("archive_files"):
            raise ValueError("Completed archive bytes or file membership changed")
        if callback:
            callback(dict(previous))
        return previous
    try:
        phase("preflight")  # Durable run identity precedes every setup mutation.
        if not configuration_path.exists():
            pending_configuration = configuration_path.with_name(configuration_path.name + ".pending")
            if pending_configuration.is_symlink():
                raise ValueError("Pending build configuration cannot be a symlink")
            pending_configuration.write_bytes(configuration)
            pending_configuration.replace(configuration_path)
        archive = _open_build_archive(output, configuration_path)
        if (archive.root / "instruments.toml").read_bytes() != configuration:
            raise ValueError("Archive configuration differs from bound preflight")
    except BaseException as exc:
        state.update(status="interrupted" if not isinstance(exc, Exception) else "failed", errors=[str(exc)])
        _write(output / "state.json", state)
        raise
    selections = []
    for item in sorted(report["files"], key=lambda value: (value.get("stream_key") or "", value["path"])):
        if item["classification"] != "telemetry":
            continue
        framing = item["framing"]
        selections.append(ImportSource(storage.safe_path(source, item["path"]), item["stream_key"],
            source_relative_path=item["path"], expected_sha256=item["sha256"],
            has_header=False, skip_blank_lines=True,
            exact_headers=tuple(tuple(header) for header in framing["exact_headers"]),
            physical_line_ordinals=True, profile_id=item["profile_id"]))
    began = time.monotonic()

    def progress(event: dict) -> None:
        # The import service reports only its own durable progress; retain the
        # milestone phase separately from the per-file status vocabulary.
        state.update({key: value for key, value in event.items() if key not in {"status", "phase"}})
        state.update(status="importing", phase="importing")
        if callback:
            callback({**state, **event, "phase": "importing"})

    try:
        phase("importing")
        service_resume = resume and (output / "import.json").exists()
        if resume and not service_resume and any(storage.segment_info(archive.root, path)["record_count"]
                                                for path in storage.segment_paths(archive.root)):
            raise ValueError("Import journal is missing for a nonempty interrupted archive")
        imported = import_files(archive, selections, journal_path=output / "import.json", resume=service_resume,
                                batch_size=batch_size, retain_original=True, callback=progress,
                                seal=False, verify=False)
        state["import"] = imported
        phase("sealing")
        _retain_sources(source, archive, report)
        archive.seal()
        phase("validating")
        validation = archive.validate()
        if not validation["valid"]:
            raise ValueError("Imported archive failed structural validation: " + "; ".join(validation["errors"][:5]))
        phase("reconciling", validation=validation)
        reconciliation = _reconcile_publishers(source, output, validate=False)
        if not reconciliation["passed"]:
            raise ValueError("Source reconciliation failed: " + "; ".join(reconciliation["errors"][:5]))
        phase("complete", record_count=reconciliation["records"], records=reconciliation["records"],
              samples=reconciliation["samples"], completed_sources=len(selections),
              validation=validation, reconciliation=reconciliation,
              archive_files=_archive_files(archive.root),
              elapsed_seconds=round(time.monotonic() - began, 3))
        return state
    except BaseException as exc:
        state.update(status="interrupted" if isinstance(exc, (KeyboardInterrupt, SystemExit)) else "failed",
                     phase=state["phase"], errors=[str(exc)])
        _write(output / "state.json", state)
        raise


def _qc_results_hash(digest, key: str, value) -> None:
    missing = value is None
    tests = {"missing": {"flag": 9 if missing else 1,
                         "reason": "missing or invalid value" if missing else None},
             "scientific_review": {"flag": 2, "reason": "scientific QC not configured or validated"}}
    _field_hash(digest, key, json.dumps(tests, sort_keys=True, separators=(",", ":")), "text")


def _record_metadata_hash(digest, metadata: dict) -> None:
    _field_hash(digest, "record_metadata", json.dumps(metadata, sort_keys=True, separators=(",", ":")), "text")


def reconcile_publishers(source: str | Path, output: str | Path, *,
                         archive_root: str | Path | None = None, validate: bool = True) -> dict:
    """Exclusively reconcile and publish evidence for an assessment."""
    raw_source = Path(source).expanduser()
    if raw_source.is_symlink():
        raise ValueError("Publisher source root cannot be a symlink")
    destination = Path(output).expanduser().resolve()
    _separate(raw_source.resolve(), destination)
    with _PublisherBuildLock(destination):
        return _reconcile_publishers(raw_source, destination, archive_root=archive_root, validate=validate)


def _reconcile_publishers(source: str | Path, output: str | Path, *,
                          archive_root: str | Path | None = None, validate: bool = True) -> dict:
    """Compare complete source scans with logical SQLite/Parquet archive reads."""
    from .publisher_profiles import get_profile
    from .publisher_preflight import report_binding

    source, output = Path(source).resolve(), Path(output).resolve()
    _separate(source, output)
    report = json.loads((output / "preflight.json").read_text())
    archive = Archive.open(archive_root or output / "archive")
    result = {"version": 1, "passed": False, "streams": {}, "errors": [],
              "full_record_reconciliation": True, "source_files_verified": 0,
              "ancillary_files_verified": 0, "gps_correction_applied": False,
              "clock_accuracy_verified": False, "scientific_acceptance": "not_evaluated"}
    if report_binding(report) != report.get("binding_sha256"):
        result["errors"].append("Preflight import binding changed")
    expected_paths = {item["path"] for item in report["files"]}
    current_paths = {path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file()}
    if current_paths != expected_paths:
        result["errors"].append("Source file membership changed since preflight")
    expected_config_digest = report["configuration_sha256"]
    expected_config = parse_config(report["configuration"].encode("utf-8"))
    if hashlib.sha256((archive.root / "instruments.toml").read_bytes()).hexdigest() != expected_config_digest:
        result["errors"].append("Archive configuration differs from preflight")
    retained_by_path = {}
    manifest_path = archive.root / "sources_manifest.json"
    if manifest_path.is_file():
        retained_by_path = {item["original_relative_path"]: item for item in json.loads(manifest_path.read_text())["files"]}
    else:
        result["errors"].append("Retained-source manifest is missing")
    groups = defaultdict(list)
    for item in report["files"]:
        original = storage.safe_path(source, item["path"])
        if not original.is_file() or storage.digest_file(original) != item["sha256"]:
            result["errors"].append("Original source hash changed: " + item["path"])
        retained = retained_by_path.get(item["path"])
        if retained is None:
            result["errors"].append("Retained source missing from manifest: " + item["path"])
        else:
            path = storage.safe_path(archive.root, retained["retained_path"])
            if (retained["sha256"] != item["sha256"] or retained["bytes"] != item["bytes"] or
                    not path.is_file() or path.stat().st_size != item["bytes"] or storage.digest_file(path) != item["sha256"]):
                result["errors"].append("Retained source hash/size mismatch: " + item["path"])
        result["source_files_verified"] += 1
        if item["classification"] == "telemetry":
            groups[item["stream_key"]].append(item)
        else:
            result["ancillary_files_verified"] += 1
    if set(retained_by_path) != expected_paths:
        result["errors"].append("Retained-source manifest membership differs from preflight")
    actual_streams = {storage.segment_info(archive.root, path)["stream_key"] for path in storage.segment_paths(archive.root)}
    if actual_streams - set(groups):
        result["errors"].append("Archive contains unplanned streams: " + ", ".join(sorted(actual_streams - set(groups))))
    offset_known = _clock_mode(report["time_reference"]) == "labview-system"
    for stream, files in sorted(groups.items()):
        expected = {key: hashlib.sha256() for key in ("payload", "time", "provenance", "record_metadata", "samples", "sample_times", "qc")}
        actual = {key: hashlib.sha256() for key in expected}
        counts = Counter()
        expected_min = expected_max = actual_min = actual_max = None
        profile_ids = set()
        stream_definition = expected_config.streams()[stream]
        for item in sorted(files, key=lambda value: value["path"]):
            profile = get_profile(item["profile_id"])
            publisher = profile.publisher
            profile_ids.add(item["profile_id"])
            headers = {tuple(header) for header in item["framing"]["exact_headers"]}
            original = storage.safe_path(source, item["path"])
            if not original.is_file():
                continue  # File absence is already an explicit source error.
            reference_parser = make_parser(stream_definition.parser)
            for record in iter_source_records(original):
                if record.kind == "blank" and not record.raw_bytes.strip():
                    counts["framing_blanks"] += 1
                    continue
                if record.fields in headers:
                    counts["framing_headers"] += 1
                    continue
                counts["source_records"] += 1
                number = counts["source_records"]
                expected["payload"].update(struct.pack("<I", len(record.raw_bytes)) + record.raw_bytes)
                _field_hash(expected["provenance"], "source", f"{item['path']}\0{record.line_number}\0{item['sha256']}\0{item['profile_id']}", "text")
                width_ok = len(record.fields) == len(publisher.fieldnames)
                native = record.fields[0] if width_ok and record.fields[0] not in profile.missing_values else None
                try:
                    event = _source_ns(native) if offset_known and native is not None else None
                except ValueError:
                    event = None
                _timestamp_hash(expected["time"], native, event)
                if event is not None:
                    expected_min = event if expected_min is None else min(expected_min, event)
                    expected_max = event if expected_max is None else max(expected_max, event)
                fields = dict(zip(publisher.fieldnames, record.fields))
                integrity_ok = width_ok and ("received_checksum" not in fields or (
                    fields["received_checksum"].strip().casefold() == fields["computed_checksum"].strip().casefold())
                )
                # Diagnostic spelling belongs to the declared parser version.
                # Time, values, integrity acceptance and acquisition identity
                # remain independently derived from the source below/above.
                diagnostics = reference_parser.parse(record.raw_bytes).diagnostics
                _record_metadata_hash(expected["record_metadata"], {
                    "acquisition_number": number, "clock_id": stream_definition.clock_id,
                    "timestamp_basis": stream_definition.timestamp_basis,
                    "timestamp_uncertainty_ns": stream_definition.timestamp_uncertainty_ns,
                    "source_sequence": None, "receive_time_ns": None,
                    "payload_encoding": "utf-8", "parsing_status": "ok" if width_ok and integrity_ok else "invalid",
                    "diagnostics": diagnostics,
                })
                if not width_ok or not integrity_ok:
                    counts["rejected_records"] += 1
                    continue
                counts["parsed_records"] += 1
                for field in publisher.fields:
                    token = fields[field.name]
                    value = (None if token in profile.missing_values else token) if field.value_type == "text" else _native_value(token, field.value_type)
                    key = f"{number}:{publisher.key}.{field.name}"
                    _field_hash(expected["samples"], key, value, field.value_type, 9 if value is None else 2)
                    _field_hash(expected["sample_times"], key, event, "int64")
                    _qc_results_hash(expected["qc"], key, value)
                    counts["source_samples"] += 1
        paths = [path for path in storage.segment_paths(archive.root) if storage.segment_info(archive.root, path)["stream_key"] == stream]
        for path in paths:
            info = storage.segment_info(archive.root, path)
            if info["config_digest"] != expected_config_digest:
                result["errors"].append(f"{stream}: segment configuration differs from preflight")
            for row in storage.iter_segment_records(archive.root, path):
                counts["archive_records"] += 1
                payload = row["native_payload"]
                actual["payload"].update(struct.pack("<I", len(payload)) + payload)
                _timestamp_hash(actual["time"], json.loads(row["source_timestamp"]), row["event_time_ns"])
                provenance = json.loads(row["source_provenance"])
                _field_hash(actual["provenance"], "source", f"{provenance.get('source_relative_path')}\0{provenance.get('ordinal')}\0{provenance.get('sha256')}\0{provenance.get('profile_id')}", "text")
                _record_metadata_hash(actual["record_metadata"], {
                    key: json.loads(row[key]) if key == "diagnostics" else row[key]
                    for key in ("acquisition_number", "clock_id", "timestamp_basis", "timestamp_uncertainty_ns",
                                "source_sequence", "receive_time_ns", "payload_encoding", "parsing_status", "diagnostics")
                })
                event = row["event_time_ns"]
                if event is not None:
                    actual_min = event if actual_min is None else min(actual_min, event)
                    actual_max = event if actual_max is None else max(actual_max, event)
            for row in storage.iter_segment_samples(archive.root, path):
                counts["archive_samples"] += 1
                value = storage.decode_value(row)
                if value != storage.decode_value(row, "native") or row["calibration_revision"] is not None:
                    counts["unexpected_transform_samples"] += 1
                key = f"{row['acquisition_number']}:{row['channel_key']}"
                _field_hash(actual["samples"], key, value, row["value_type"], row["qc"])
                _field_hash(actual["sample_times"], key, row["event_time_ns"], "int64")
                _field_hash(actual["qc"], key, json.dumps(row["qc_results"], sort_keys=True, separators=(",", ":")), "text")
        checks = {"record_count": counts["source_records"] == counts["archive_records"],
                  "sample_count": counts["source_samples"] == counts["archive_samples"],
                  "payload_bytes_and_order": expected["payload"].digest() == actual["payload"].digest(),
                  "native_and_normalized_timestamps": expected["time"].digest() == actual["time"].digest(),
                  "source_file_hash_ordinal_and_profile": expected["provenance"].digest() == actual["provenance"].digest(),
                  "record_identity_clock_status_and_diagnostics": expected["record_metadata"].digest() == actual["record_metadata"].digest(),
                  "every_typed_value_channel_and_qc": expected["samples"].digest() == actual["samples"].digest(),
                  "every_sample_timestamp": expected["sample_times"].digest() == actual["sample_times"].digest(),
                  "individual_qc_results": expected["qc"].digest() == actual["qc"].digest(),
                  "coverage": (expected_min, expected_max) == (actual_min, actual_max)}
        result["streams"][stream] = {"records": counts["archive_records"], "samples": counts["archive_samples"],
            "accounting": dict(counts), "profiles": sorted(profile_ids), "checks": checks,
            "source_digests": {key: value.hexdigest() for key, value in expected.items()},
            "archive_digests": {key: value.hexdigest() for key, value in actual.items()}}
        if counts["unexpected_transform_samples"]:
            result["errors"].append(f"{stream}: {counts['unexpected_transform_samples']} samples have unexpected scientific transforms")
        result["errors"].extend(f"{stream}: {name} failed" for name, passed in checks.items() if not passed)
    result["records"] = sum(value["records"] for value in result["streams"].values())
    result["samples"] = sum(value["samples"] for value in result["streams"].values())
    result["archive_validation"] = archive.validate() if validate else {"valid": None, "note": "separately requested"}
    if validate and not result["archive_validation"]["valid"]:
        result["errors"].extend(result["archive_validation"]["errors"])
    result["passed"] = not result["errors"]
    _write(output / "reconciliation.json", result)
    _write(output / "conversion.json", {"version": 1, "status": "reconciled" if result["passed"] else "reconciliation_failed",
        "time_reference": report["time_reference"], "imported_records": result["records"],
        "source_files": report["files"], "gps_correction_applied": False})
    return result
