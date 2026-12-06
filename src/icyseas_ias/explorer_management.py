"""Small local Explorer registry and persistent, single-worker ingestion jobs.

All operator paths are relative to explicitly configured roots. This module is
an orchestration adapter; parsing and scientific processing stay in IAS.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .archive import Archive
from .config import load_config
from . import storage

MAX_SELECTIONS = 1000
MAX_DISCOVERY = 5000
MAX_ARCHIVE_ENTRIES = 100_000
MAX_MESSAGES = 100


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _wire(value: Any, key: str = "") -> Any:
    """Keep nanosecond integers lossless in browser-facing JSON."""
    if isinstance(value, dict):
        return {name: _wire(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_wire(item, key) for item in value]
    if isinstance(value, int) and not isinstance(value, bool) and key.endswith("_ns"):
        return str(value)
    return value


def contained_path(root: Path, label: str, *, directory: bool = False, exists: bool = True) -> Path:
    """Reject absolute paths, traversal, and every symlink component."""
    if not label or len(label) > 1024 or "\\" in label or "\x00" in label:
        raise ValueError("Select a relative path from the configured root")
    relative = Path(label)
    if relative.is_absolute() or any(part in {"..", "."} for part in label.split("/")):
        raise ValueError("Path traversal and absolute paths are not allowed")
    candidate = root / relative
    for parent in (candidate, *candidate.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError("Symlink paths are not allowed")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Path is outside the configured root")
    if exists and (not resolved.exists() or (directory and not resolved.is_dir()) or (not directory and not resolved.is_file())):
        raise ValueError("Selected path does not exist or has the wrong type")
    return resolved


def _archive_snapshot(root: Path) -> dict:
    """Bounded metadata-only change detection, with strict internal containment.

    No archive bytes are hashed or scientific rows decoded. ctime and inode
    detect replacements and same-size edits even if mtime is restored.
    """
    files = {}
    entries = []
    size = count = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as scan:
            for entry in scan:
                info = entry.stat(follow_symlinks=False)
                label = Path(entry.path).relative_to(root).as_posix()
                analysis_metadata = label == 'analysis' or label.startswith('analysis/')
                if stat.S_ISLNK(info.st_mode):
                    raise ValueError("Archive contains a symlink or an escaping path")
                stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode]
                count += 1
                if count > MAX_ARCHIVE_ENTRIES:
                    raise ValueError("Archive contains too many filesystem entries")
                if stat.S_ISDIR(info.st_mode):
                    # Child paths capture membership changes; directory mtimes
                    # also change for disposable SQLite coordination files.
                    if not analysis_metadata:
                        entries.append([label, [info.st_dev, info.st_ino, info.st_mode]])
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    if label == '.writer.lock':
                        continue
                    sqlite_sidecar = label.startswith("streams/") or label.startswith("catalog.sqlite-")
                    if sqlite_sidecar and (label.endswith(".sqlite-shm") or (label.endswith(".sqlite-wal") and info.st_size == 0)):
                        continue
                    if not analysis_metadata:
                        entries.append([label, stamp])
                    size += info.st_size
                    files[label] = stamp
                else:
                    raise ValueError("Archive contains an unsupported special file")
    root_info = root.stat()
    payload = [root_info.st_dev, root_info.st_ino, sorted(entries)]
    fingerprint = sha256(json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    return {"fingerprint": fingerprint, "files": files, "size_bytes": size}


def _archive_tree(root: Path) -> int:
    return _archive_snapshot(root)["size_bytes"]


def _save(path: Path, value: Any) -> None:
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    with temporary.open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)


class SourceSelection(RegisterRequest):
    stream: str = Field(min_length=1, max_length=256)
    has_header: bool | None = None
    skip_blank_lines: bool = False


class BuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    config: str = Field(min_length=1, max_length=1024)
    sources: list[SourceSelection] = Field(min_length=1, max_length=MAX_SELECTIONS)
    retain_original: bool = True


class PublisherPreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)
    time_reference: Literal["unresolved", "labview-system"] = "unresolved"


class PublisherBuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    preflight_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ExplorerManager:
    def __init__(self, archive_root: str | Path, import_root: str | Path, state_root: str | Path):
        self.archive_root = Path(archive_root).resolve()
        self.import_root = Path(import_root).resolve()
        self.state_root = Path(state_root).resolve()
        for root in (self.archive_root, self.import_root, self.state_root):
            root.mkdir(parents=True, exist_ok=True)
        self.jobs_root = self.state_root / "jobs"
        self.jobs_root.mkdir(exist_ok=True)
        self.preflights_root = self.state_root / "publisher-preflights"
        self.preflights_root.mkdir(exist_ok=True)
        self.registry_file = self.state_root / "archives.json"
        self._lock = threading.RLock()
        self.registry: dict[str, dict] = json.loads(self.registry_file.read_text()) if self.registry_file.exists() else {}
        self.inspections_file = self.state_root / "inspections.json"
        self._inspections: dict[str, dict] = json.loads(self.inspections_file.read_text()) if self.inspections_file.exists() else {}
        self._inspection_locks: dict[str, threading.RLock] = {}
        self._validation_locks: dict[str, threading.Lock] = {}
        self._validation_completed: dict[str, int] = {}
        self._validating: set[str] = set()
        self.jobs = self._read_jobs(self.jobs_root)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ias-import")

    @staticmethod
    def _read_jobs(root: Path) -> dict[str, dict]:
        jobs = {}
        for path in root.glob("*.json"):
            job = json.loads(path.read_text())
            if job["status"] in {"queued", "running"}:
                job.update(status="interrupted", updated_at=_now())
                recovery = ("Resume this assessment with ias publishers build --resume."
                            if job.get("kind") == "publishers" else "Start a new job with a new name.")
                job["errors"].append("Server stopped before this import completed; partial archive was not registered. " + recovery)
                for source in job.get("sources", []):
                    if source["status"] == "running":
                        source["status"] = "interrupted"
                _save(path, job)
            jobs[job["id"]] = job
        return jobs

    def close(self) -> None:
        if getattr(self, "_friendly_shutdown", False) and any(job["status"] in {"queued", "running"} for job in self.jobs.values()):
            print("Finishing active imports before closing Explorer. This can take several minutes; "
                  "keep this window open to preserve the current work.", flush=True)
        self._executor.shutdown(wait=True)

    def _archive_lock(self, archive_id: str, *, validation: bool = False):
        with self._lock:
            locks = self._validation_locks if validation else self._inspection_locks
            return locks.setdefault(archive_id, threading.Lock() if validation else threading.RLock())

    def _registered(self, archive_id: str) -> dict:
        with self._lock:
            if archive_id not in self.registry:
                raise HTTPException(404, "Unknown registered archive")
            return deepcopy(self.registry[archive_id])

    def open_archive(self, archive_id: str) -> Archive:
        item = self._registered(archive_id)
        path = contained_path(self.archive_root, item["path"], directory=True)
        _archive_snapshot(path)
        return Archive.open(path)

    @staticmethod
    def _unchecked(previous: dict, message: str) -> dict:
        return {"valid": False, "status": "not_checked", "errors": [], "warnings": [message],
                "previous_valid": previous.get("valid") if previous.get("status") != "not_checked" else previous.get("previous_valid"),
                "checked_at": previous.get("checked_at"), "segments": previous.get("segments", 0)}

    def _segments(self, root: Path, snapshot: dict, previous: dict | None = None, *, allow_scan: bool = False) -> tuple[list[dict], bool]:
        """Prefer writer-published catalog statistics; scan only explicit checks.

        A changed, unindexed segment must not make an ordinary catalog request
        decode millions of observations. Such counts remain clearly last-known
        until the catalog is rebuilt or the operator explicitly validates.
        """
        indexed = {}
        catalog = root / "catalog.sqlite"
        if catalog.exists():
            try:
                with storage.connect_read(catalog) as database:
                    indexed = {row["path"]: dict(row) for row in database.execute("SELECT * FROM segments")}
            except (OSError, sqlite3.DatabaseError):
                pass
        old_files = (previous or {}).get("files", {})
        old_segments = {row["path"]: row for row in (previous or {}).get("segments", [])}
        files = snapshot["files"]
        catalog_names = {"catalog.sqlite", "catalog.sqlite-wal"}
        catalog_mtime = max((stamp[3] for name, stamp in files.items() if name in catalog_names), default=-1)
        catalog_changed = any(files.get(name) != old_files.get(name) for name in catalog_names)
        result = []
        complete = True
        for path in storage.segment_paths(root):
            label = path.relative_to(root).as_posix()
            stamp = files.get(label)
            wal = files.get(label + "-wal")
            unchanged = stamp == old_files.get(label) and wal == old_files.get(label + "-wal") and label in old_segments
            latest = max(stamp[3] if stamp else 0, wal[3] if wal else 0)
            if label in indexed and (unchanged or catalog_changed or catalog_mtime >= latest):
                result.append(indexed[label])
            elif unchanged:
                result.append(old_segments[label])
            elif allow_scan:
                result.append(storage.segment_info(root, path))
            else:
                complete = False
                if label in indexed:
                    result.append(indexed[label])
                elif label in old_segments:
                    result.append(old_segments[label])
        return result, complete

    def _summary(self, archive: Archive, archive_id: str, label: str, validation: dict,
                 *, snapshot: dict | None = None, previous: dict | None = None, allow_scan: bool = False) -> tuple[dict, dict]:
        snapshot = snapshot or _archive_snapshot(archive.root)
        info = archive.archive_info()
        segments, complete = self._segments(archive.root, snapshot, previous, allow_scan=allow_scan)
        starts = [row["min_event_time_ns"] for row in segments if row["min_event_time_ns"] is not None]
        ends = [row["max_event_time_ns"] for row in segments if row["max_event_time_ns"] is not None]
        marker = archive.root / "format.json"
        version = json.loads(marker.read_text()).get("version") if marker.exists() else info["archive"]["version"]
        result = {"id": archive_id, "name": info["archive"]["deployment_name"], "path": label,
            "deployment_id": info["archive"]["deployment_uuid"], "start_ns": min(starts) if starts else None,
            "end_ns": max(ends) if ends else None, "instrument_count": len(info["instruments"]),
            "channel_count": len(info["channels"]), "record_count": sum(row["record_count"] for row in segments),
            "sample_count": sum(row["sample_count"] for row in segments), "size_bytes": snapshot["size_bytes"],
            "format_version": version, "validation": validation, "available": True, "metadata_current": complete}
        if not complete:
            last = (previous or {}).get("summary", {})
            for key in ("record_count", "sample_count", "start_ns", "end_ns"):
                if key in last:
                    result[key] = last[key]
            result["validation"] = {**validation, "warnings": [*validation.get("warnings", []),
                "Catalog statistics do not cover every changed segment; counts and coverage are last-known. Rebuild the catalog or explicitly validate the archive."]}
        result = _wire(result)
        inspection = {**snapshot, "summary": result, "archive_info": info, "segments": segments}
        return result, inspection

    def _publish(self, archive_id: str, summary: dict, inspection: dict | None = None) -> None:
        with self._lock:
            if summary != self.registry.get(archive_id):
                self.registry[archive_id] = deepcopy(summary)
                _save(self.registry_file, self.registry)
            if inspection is not None and inspection != self._inspections.get(archive_id):
                self._inspections[archive_id] = deepcopy(inspection)
                _save(self.inspections_file, self._inspections)

    def _inspect(self, archive_id: str) -> dict:
        with self._archive_lock(archive_id):
            item = self._registered(archive_id)
            with self._lock:
                previous = deepcopy(self._inspections.get(archive_id))
            try:
                path = contained_path(self.archive_root, item["path"], directory=True)
                snapshot = _archive_snapshot(path)
                if previous and previous["fingerprint"] == snapshot["fingerprint"]:
                    self._publish(archive_id, previous["summary"])
                    return previous
                validation = self._unchecked(item["validation"],
                    "Archive files changed since the last validation; validation has not been rerun." if previous else
                    "No saved change fingerprint accompanies the previous validation; explicitly validate to confirm the current files.")
                baseline = previous or {"summary": item}
                result, inspection = self._summary(Archive.open(path), archive_id, item["path"], validation,
                                                   snapshot=snapshot, previous=baseline)
                self._publish(archive_id, result, inspection)
                return inspection
            except Exception as exc:
                unavailable = {**item, "available": False, "validation": {
                    "valid": False, "status": "unavailable", "errors": [f"Archive is unavailable or cannot be inspected: {exc}"],
                    "warnings": ["Displayed metadata is from the last successful inspection."], "segments": 0}}
                self._publish(archive_id, unavailable)
                return {"summary": unavailable, "archive_info": {}, "segments": []}

    def register(self, label: str, *, _validated: tuple[dict, str] | None = None) -> dict:
        path = contained_path(self.archive_root, label, directory=True)
        canonical = path.relative_to(self.archive_root).as_posix()
        with self._lock:
            archive_id = next((key for key, item in self.registry.items() if item["path"] == canonical), uuid4().hex)
        with self._archive_lock(archive_id, validation=True):
            snapshot = _archive_snapshot(path)
            with self._lock:
                previous = deepcopy(self._inspections.get(archive_id))
            if previous and previous["fingerprint"] == snapshot["fingerprint"] and previous["summary"]["validation"]["valid"]:
                return deepcopy(previous["summary"])
            archive = Archive.open(path)
            validation = _validated[0] if _validated is not None and _validated[1] == snapshot["fingerprint"] else archive.validate()
            if not validation["valid"]:
                raise HTTPException(422, {"message": "Archive validation failed", "validation": validation})
            after = _archive_snapshot(path)
            if after["fingerprint"] != snapshot["fingerprint"]:
                raise HTTPException(409, "Archive changed during validation; retry when its writer is idle")
            validation = {**validation, "status": "checked", "checked_at": _now()}
            result, inspection = self._summary(archive, archive_id, canonical, validation, snapshot=after, previous=previous, allow_scan=True)
            self._publish(archive_id, result, inspection)
            return deepcopy(result)

    def archives(self) -> list[dict]:
        with self._lock:
            ids = list(self.registry)
        return [deepcopy(self._inspect(archive_id)["summary"]) for archive_id in ids]

    def metadata(self, archive_id: str) -> dict:
        inspection = self._inspect(archive_id)
        result = inspection["summary"]
        if not result["available"]:
            raise HTTPException(422, result["validation"]["errors"][0])
        return _wire(deepcopy({**result, **inspection["archive_info"], "segments": inspection["segments"]}))

    def validate(self, archive_id: str) -> dict:
        """Explicit expensive verification, coalescing simultaneous requests."""
        requested = time.monotonic_ns()
        with self._archive_lock(archive_id, validation=True):
            with self._lock:
                completed = self._validation_completed.get(archive_id, 0)
            if completed >= requested:
                return deepcopy(self._inspect(archive_id)["summary"])
            inspection = self._inspect(archive_id)
            item = inspection["summary"]
            if not item["available"]:
                raise HTTPException(422, item["validation"]["errors"][0])
            path = contained_path(self.archive_root, item["path"], directory=True)
            before = _archive_snapshot(path)
            with self._lock:
                self._validating.add(archive_id)
            try:
                validation = Archive.open(path).validate()
                after = _archive_snapshot(path)
                validation = {**validation, "status": "checked", "checked_at": _now()}
                if before["fingerprint"] != after["fingerprint"]:
                    validation = self._unchecked(validation, "Archive changed while validation was running; its current files have not been checked.")
                with self._archive_lock(archive_id):
                    result, updated = self._summary(Archive.open(path), archive_id, item["path"], validation,
                                                    snapshot=after, previous=inspection, allow_scan=True)
                    self._publish(archive_id, result, updated)
                with self._lock:
                    self._validation_completed[archive_id] = time.monotonic_ns()
                return deepcopy(result)
            finally:
                with self._lock:
                    self._validating.discard(archive_id)

    def candidates(self) -> dict:
        result: dict[str, Any] = {"archives": [], "configs": [], "sources": [], "truncated": False}
        scanned = 0
        for root, kind in ((self.archive_root, "archives"), (self.import_root, "sources")):
            for parent, directories, files in os.walk(root, followlinks=False):
                scanned += 1 + len(directories)
                if scanned > MAX_DISCOVERY:
                    result["truncated"] = True
                    return result
                directories[:] = sorted(name for name in directories if not name.startswith(".") and not (Path(parent) / name).is_symlink())
                relative_parent = Path(parent).relative_to(root)
                if len(relative_parent.parts) >= 8:
                    if directories:
                        result["truncated"] = True
                    directories[:] = []
                if kind == "archives" and "instruments.toml" in files and relative_parent.parts:
                    label = relative_parent.as_posix()
                    result["archives"].append({"path": label, "label": label})
                    directories[:] = []
                for name in sorted(files):
                    scanned += 1
                    if scanned > MAX_DISCOVERY:
                        result["truncated"] = True
                        return result
                    path = Path(parent) / name
                    if kind != "sources" or name.startswith(".") or path.is_symlink() or not path.is_file():
                        continue
                    label = path.relative_to(root).as_posix()
                    if path.suffix.lower() == ".toml":
                        if path.stat().st_size > 2 * 1024 * 1024:
                            continue
                        try:
                            config = load_config(path)
                        except (ValueError, OSError):
                            continue
                        result["configs"].append({"path": label, "label": label,
                            "streams": [{"key": stream.key, "label": stream.key} for stream in config.streams().values()]})
                    else:
                        result["sources"].append({"path": label, "label": label, "size_bytes": path.stat().st_size})
        return result

    def _persist(self, job: dict) -> None:
        job["updated_at"] = _now()
        _save(self.jobs_root / f'{job["id"]}.json', job)

    def job(self, job_id: str) -> dict:
        with self._lock:
            if job_id not in self.jobs:
                raise HTTPException(404, "Unknown import job")
            return deepcopy(self.jobs[job_id])

    def list_jobs(self) -> list[dict]:
        with self._lock:
            return deepcopy(list(self.jobs.values()))

    def _publisher_source(self, label: str) -> Path:
        # A single explicit sentinel means the selected source folder itself.
        # All other paths retain the normal traversal/symlink checks.
        if label == ".":
            if not self.import_root.is_dir():
                raise ValueError("The selected source folder is unavailable")
            return self.import_root
        return contained_path(self.import_root, label, directory=True)

    def publisher_preflight(self, request: PublisherPreflightRequest) -> dict:
        """Full source inspection is explicit and runs outside the catalog lock."""
        from .publisher_preflight import preflight_publishers
        source = self._publisher_source(request.path)
        report = preflight_publishers(source, time_reference=request.time_reference)
        token = uuid4().hex
        _save(self.preflights_root / f"{token}.json", {"path": request.path, "report": report})
        return _wire({"id": token, "path": request.path,
                      **{key: value for key, value in report.items()
                         if key not in {"source_root", "configuration"}}})

    def build_publishers(self, request: PublisherBuildRequest) -> dict:
        cached = self.preflights_root / f"{request.preflight_id}.json"
        if not cached.is_file():
            raise ValueError("Publisher preflight is unavailable; scan the source directory again")
        evidence = json.loads(cached.read_text())
        report = evidence["report"]
        if not report["ready"]:
            raise HTTPException(422, {"message": "Publisher preflight has unresolved blockers", "errors": report["errors"]})
        source = self._publisher_source(evidence["path"])
        if str(source) != report.get("source_root"):
            raise ValueError("Source folder changed. Run publisher preflight again before building an archive.")
        destination = contained_path(self.archive_root, request.name, directory=True, exists=False)
        with self._lock:
            if destination.exists() or any(item["name"] == request.name for item in self.jobs.values()):
                raise HTTPException(409, "Archive name already exists; select a new name")
            if sum(item["status"] in {"queued", "running"} for item in self.jobs.values()) >= 8:
                raise HTTPException(429, "Import queue is full")
            now = _now()
            sources = [{"path": item["path"], "stream": item["stream_key"],
                        "status": "queued", "record_count": 0}
                       for item in sorted(report["files"], key=lambda value: (value.get("stream_key") or "", value["path"]))
                       if item["classification"] == "telemetry"]
            job = {"id": uuid4().hex, "name": request.name, "kind": "publishers",
                   "archive_root": str(self.archive_root), "import_root": str(self.import_root),
                   "source_root": evidence["path"], "preflight_id": request.preflight_id,
                   "status": "queued", "phase": "preflight", "archive_id": None,
                   "created_at": now, "updated_at": now, "record_count": 0,
                   "provisional_record_count": 0, "completed_sources": 0,
                   "total_sources": len(sources), "sources": sources,
                   "warnings": report.get("warnings", [])[:MAX_MESSAGES], "errors": [],
                   "validation": None, "reconciliation": None, "preflight_totals": report["totals"],
                   "scientific_acceptance": "not_evaluated", "gps_correction_applied": False}
            self.jobs[job["id"]] = job
            self._persist(job)
            self._executor.submit(self._run_publishers, job["id"], evidence)
            return deepcopy(job)

    def _run_publishers(self, job_id: str, evidence: dict) -> None:
        from .publisher_conversion import build_publishers
        with self._lock:
            job = self.jobs[job_id]
            job.update(status="running", phase="preflight")
            self._persist(job)
        last_save = time.monotonic()

        def progress(event):
            nonlocal last_save
            with self._lock:
                phase = event.get("phase", event.get("state", event.get("status", "importing")))
                changed = job.get("phase") != phase
                job["phase"] = phase
                job["record_count"] = event.get("committed_records", job["record_count"])
                job["provisional_record_count"] = event.get("record_count", job["record_count"])
                job["completed_sources"] = event.get("completed_sources", job["completed_sources"])
                path = event.get("path")
                if path is not None:
                    for index, item in enumerate(job["sources"]):
                        if item["path"] == path:
                            item["record_count"] = event.get("source_committed_records", item["record_count"])
                            item["status"] = "completed" if job["completed_sources"] > index else "running"
                            break
                if changed or time.monotonic() - last_save >= 0.5:
                    self._persist(job)
                    last_save = time.monotonic()

        try:
            source = self._publisher_source(evidence["path"])
            destination = contained_path(self.archive_root, job["name"], directory=True, exists=False)
            result = build_publishers(source, destination, preflight=evidence["report"], callback=progress)
            if result["status"] != "complete":
                raise ValueError("Publisher import did not complete verification")
            archive = Archive.open(destination / "archive")
            # The conversion evidence already separates structural integrity
            # from full source reconciliation. Registration must validate the
            # same snapshot before making it visible in the catalog.
            reconciliation = json.loads((destination / "reconciliation.json").read_text())
            validation = result.get("validation", reconciliation.get("archive_validation"))
            if validation is None or not isinstance(validation.get("valid"), bool):
                validation = archive.validate()
            if not validation["valid"] or not reconciliation["passed"]:
                raise ValueError("Publisher preservation verification failed")
            registered = self.register(job["name"] + "/archive",
                                       _validated=(validation, _archive_snapshot(archive.root)["fingerprint"]))
            with self._lock:
                job.update(status="completed", phase="complete", archive_id=registered["id"],
                           completed_sources=job["total_sources"],
                           record_count=reconciliation.get("records", job["record_count"]),
                           validation=validation, reconciliation=reconciliation)
                job["import_result"] = {key: result.get("import", {}).get(key, report_count)
                                        for key, report_count in evidence["report"]["totals"].items()
                                        if key in {"parsed_records", "rejected_records", "invalid_fields", "missing_fields"}}
                job["provisional_record_count"] = job["record_count"]
                for item in job["sources"]:
                    item["status"] = "completed"
                self._persist(job)
        except Exception as exc:
            with self._lock:
                job.update(status="failed", phase="failed")
                job["errors"].append(str(exc))
                self._persist(job)

    def build(self, request: BuildRequest) -> dict:
        configuration = contained_path(self.import_root, request.config)
        if configuration.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("Configuration exceeds the 2 MiB limit")
        config = load_config(configuration)
        seen = set()
        for source in request.sources:
            contained_path(self.import_root, source.path)
            if source.stream not in config.streams():
                raise ValueError(f"Unknown stream: {source.stream}")
            if config.streams()[source.stream].parser.type != "csv" and (source.has_header is not None or source.skip_blank_lines):
                raise ValueError("Per-source CSV framing options cannot be applied to non-CSV sources")
            pair = (source.path, source.stream)
            if pair in seen:
                raise ValueError("Duplicate source/stream selection")
            seen.add(pair)
        destination = contained_path(self.archive_root, request.name, directory=True, exists=False)
        with self._lock:
            if destination.exists() or any(j["name"] == request.name for j in self.jobs.values()):
                raise HTTPException(409, "Archive name already exists; select a new name")
            active = sum(job["status"] in {"queued", "running"} for job in self.jobs.values())
            if active >= 8:
                raise HTTPException(429, "Import queue is full")
            now = _now()
            job = {"id": uuid4().hex, "name": request.name, "config": request.config,
                "archive_root": str(self.archive_root), "import_root": str(self.import_root),
                "status": "queued", "archive_id": None, "created_at": now, "updated_at": now,
                "completed_sources": 0, "total_sources": len(request.sources), "record_count": 0,
                "warnings": [], "errors": [], "validation": None,
                "sources": [{**source.model_dump(), "status": "queued", "record_count": 0} for source in request.sources]}
            self.jobs[job["id"]] = job
            self._persist(job)
            self._executor.submit(self._run, job["id"], request.retain_original)
            return deepcopy(job)

    def _run(self, job_id: str, retain_original: bool) -> None:
        with self._lock:
            job = self.jobs[job_id]
            job["status"] = "running"
            self._persist(job)
        archive = None
        current = None
        try:
            configuration = contained_path(self.import_root, job["config"])
            destination = contained_path(self.archive_root, job["name"], directory=True, exists=False)
            archive = Archive.create(destination, configuration)
            from .import_service import ImportSource, import_files
            selections = [ImportSource(
                path=contained_path(self.import_root, item["path"]), stream=item["stream"],
                source_relative_path=item["path"], has_header=item.get("has_header"),
                skip_blank_lines=item.get("skip_blank_lines", False),
            ) for item in job["sources"]]
            last_save = time.monotonic()

            def progress(event):
                nonlocal last_save, current
                with self._lock:
                    previous_phase = job.get("phase")
                    job["phase"] = event.get("state", "importing")
                    job["record_count"] = event.get("committed_records", job["record_count"])
                    job["provisional_record_count"] = event.get("record_count", job["record_count"])
                    job["completed_sources"] = event.get("completed_sources", job["completed_sources"])
                    index = event.get("source_index")
                    if isinstance(index, int) and 0 <= index < len(job["sources"]):
                        current = job["sources"][index]
                        current["status"] = "completed" if job["completed_sources"] > index else "running"
                        current["record_count"] = event.get("source_committed_records", current["record_count"])
                    for diagnostic in event.get("diagnostics", []):
                        message = str(diagnostic)
                        if message not in job["warnings"] and len(job["warnings"]) < MAX_MESSAGES:
                            job["warnings"].append(message)
                    if previous_phase != job["phase"] or time.monotonic() - last_save >= 0.5:
                        self._persist(job)
                        last_save = time.monotonic()

            imported = import_files(archive, selections, batch_size=1000,
                                    retain_original=retain_original, callback=progress,
                                    seal=True, verify=False)
            with self._lock:
                job["import_result"] = imported
                job["record_count"] = imported["committed_records"]
                job["provisional_record_count"] = imported["committed_records"]
                job["completed_sources"] = len(job["sources"])
                job["phase"] = "validating"
                for item, result in zip(job["sources"], imported["sources"]):
                    item.update(status="completed", record_count=result.get("committed_records", result.get("records", 0)))
                self._persist(job)
            validation_fingerprint = _archive_snapshot(archive.root)["fingerprint"]
            validation = archive.validate()
            with self._lock:
                job["validation"] = validation
                job["warnings"] = (job["warnings"] + validation.get("warnings", []))[:MAX_MESSAGES]
            if not validation["valid"]:
                raise ValueError("Imported archive failed validation")
            registered = self.register(job["name"], _validated=(validation, validation_fingerprint))
            with self._lock:
                job.update(status="completed", phase="complete", archive_id=registered["id"])
                self._persist(job)
        except Exception as exc:
            with self._lock:
                job["status"] = "failed"
                job["errors"].append(str(exc))
                if current is not None and current["status"] == "running":
                    current["status"] = "failed"
                if archive is not None and job["validation"] is None:
                    try:
                        # A failed writer batch rolls back its active segment.
                        # Reconcile progress with actual durable records.
                        stats = [storage.segment_info(archive.root, path) for path in storage.segment_paths(archive.root)]
                        job["record_count"] = sum(item["record_count"] for item in stats)
                        if current is not None and current["status"] == "failed":
                            committed = sum(item["record_count"] for item in stats if item["stream_key"] == current["stream"])
                            earlier = sum(source["record_count"] for source in job["sources"]
                                          if source["stream"] == current["stream"] and source["status"] == "completed")
                            current["record_count"] = max(0, committed - earlier)
                        job["validation"] = archive.validate()
                    except Exception as validation_error:
                        job["errors"].append(f"Validation unavailable: {validation_error}")
                self._persist(job)


def create_explorer_app(archive_root: str | Path, import_root: str | Path, state_root: str | Path,
                        *, workspace=None) -> FastAPI:
    manager = ExplorerManager(archive_root, import_root, state_root)
    if workspace is not None:
        workspace.attach(manager)

    @asynccontextmanager
    async def lifespan(_app):
        yield
        manager.close()

    app = FastAPI(title="IAS Explorer API", version="0.2.0", lifespan=lifespan,
                  description="Local operator API. Run one API worker, bind localhost, and configure trusted storage roots.")
    app.state.explorer = manager

    @app.exception_handler(ValueError)
    async def invalid(_request: Request, exc: ValueError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(OSError)
    @app.exception_handler(sqlite3.DatabaseError)
    async def inaccessible(_request: Request, exc: Exception):
        return JSONResponse(status_code=422, content={"detail": f"Selected archive or source is unavailable: {exc}"})

    @app.get("/explorer/archives")
    def archives():
        return manager.archives()

    @app.post("/explorer/archives", status_code=201)
    def register(body: RegisterRequest):
        return manager.register(body.path)

    @app.get("/explorer/archives/{archive_id}")
    def metadata(archive_id: str):
        return manager.metadata(archive_id)

    @app.post("/explorer/archives/{archive_id}/validate")
    def validate(archive_id: str):
        return manager.validate(archive_id)

    @app.get("/explorer/candidates")
    def candidates():
        return manager.candidates()

    @app.get("/explorer/jobs")
    def jobs():
        return manager.list_jobs()

    @app.post("/explorer/jobs", status_code=202)
    def build(body: BuildRequest):
        return manager.build(body)

    @app.post("/explorer/publishers/preflight")
    def publisher_preflight(body: PublisherPreflightRequest):
        return manager.publisher_preflight(body)

    @app.post("/explorer/publishers/jobs", status_code=202)
    def publisher_build(body: PublisherBuildRequest):
        return manager.build_publishers(body)

    @app.get("/explorer/jobs/{job_id}")
    def job(job_id: str):
        return manager.job(job_id)

    from .explorer_config import create_configuration_router
    from .explorer_queries import create_science_router
    from .explorer_exports import create_export_router
    from .explorer_workspace import create_workspace_router
    from .manual_flags import create_manual_flag_router
    from .analysis_profiles import create_analysis_profile_router
    app.include_router(create_workspace_router(manager, workspace))
    app.include_router(create_configuration_router(lambda: manager.import_root))
    app.include_router(create_analysis_profile_router(manager))
    app.include_router(create_manual_flag_router(manager))
    app.include_router(create_export_router(manager.open_archive, manager.state_root / "query-cache"))
    app.include_router(create_science_router(manager.open_archive, cache_root=manager.state_root / 'query-cache'))
    return app
