"""Bounded background CSV exports; scientific rows remain in the IAS services."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime, timezone
from hashlib import sha256
import json
import shutil
import tempfile
from threading import Event, RLock
from time import monotonic
from typing import Any, Callable
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .archive import Archive
from .explorer_management import _archive_snapshot
from .explorer_queries import ExplorerQuery, _guard
from .analysis import ENGINE_VERSION, profile_digest
from .manual_flags import ManualFlagSnapshot, MANUAL_FLAGS_VERSION, load_manual_flags, latest_revision

MAX_EXPORTS = 8
RETENTION_SECONDS = 1800
DISK_RESERVE_BYTES = 256 * 1024 * 1024


class _ExportStopped(Exception):
    pass


@dataclass
class _Export:
    id: str
    archive_id: str
    request: Any
    archive: Archive
    fingerprint: str
    manual_flags: ManualFlagSnapshot
    stopped: Event = field(default_factory=Event)
    status: str = "queued"
    phase: str = "preparing"
    processed_points: int = 0
    processed_source_points: int = 0
    total_points: int | None = None
    error: str | None = None
    finished: float | None = None
    downloads: int = 0


class ExportService:
    def __init__(self, resolve_archive: Callable[[str], Archive], cache_root: Path | None = None):
        self.resolve_archive = resolve_archive
        if cache_root is not None:
            cache_root.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="ias-exports-", dir=cache_root))
        self.jobs: dict[str, _Export] = {}
        self.lock = RLock()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ias-export")
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            for job in self.jobs.values():
                if job.status in {"queued", "running"}:
                    job.stopped.set()
        self.worker.shutdown(wait=True, cancel_futures=True)
        shutil.rmtree(self.root, ignore_errors=True)

    def _prune(self):
        expired = [key for key, job in self.jobs.items()
                   if job.finished is not None and not job.downloads
                   and monotonic() - job.finished >= RETENTION_SECONDS]
        for key in expired:
            self.jobs.pop(key)
            (self.root / (key + ".csv")).unlink(missing_ok=True)
            (self.root / (key + ".analysis.json")).unlink(missing_ok=True)

    def start(self, archive_id: str, request):
        from .explorer_queries import _prepare
        archive = self.resolve_archive(archive_id)
        keys, left, right, timestamp, step = _prepare(archive, request)
        if request.mode == "latest" and request.timestamp is None:
            request = request.model_copy(update={"timestamp": str(timestamp)})
        snapshot = load_manual_flags(archive.root)
        from .explorer_queries import _check_manual_revision
        _check_manual_revision(request, snapshot.revision)
        fingerprint = _archive_snapshot(archive.root)["fingerprint"]
        with self.lock:
            self._prune()
            if self.closed:
                raise HTTPException(503, "Explorer is shutting down. Reopen it to export data.")
            if len(self.jobs) >= MAX_EXPORTS:
                # Evict ready results first; active/queued work is never lost.
                completed = sorted((job for job in self.jobs.values() if job.finished is not None and not job.downloads),
                                   key=lambda job: job.finished)
                if not completed:
                    raise HTTPException(429, "The export queue is full. Wait for an export or cancel one before trying again.")
                oldest = completed[0]
                self.jobs.pop(oldest.id)
                (self.root / (oldest.id + ".csv")).unlink(missing_ok=True)
                (self.root / (oldest.id + ".analysis.json")).unlink(missing_ok=True)
            job = _Export(uuid4().hex, archive_id, request, archive, fingerprint, snapshot)
            if request.mode == "series":
                job.total_points = ((right - left + step - 1) // step) * len(keys)
            elif request.mode in {"at", "latest"}:
                job.total_points = len(keys)
            self.jobs[job.id] = job
            self.worker.submit(self._run, job)
            return self._status(job)

    def _get(self, archive_id: str, job_id: str) -> _Export:
        self._prune()
        job = self.jobs.get(job_id)
        if job is None or job.archive_id != archive_id:
            raise HTTPException(404, "This export is unavailable or expired. Start a new export.")
        return job

    @staticmethod
    def _status(job: _Export):
        return {"job_id": job.id, "status": job.status, "phase": job.phase,
                "processed_points": job.processed_points, "total_points": job.total_points,
                "processed_source_points": job.processed_source_points,
                "error": job.error,
                "download_url": f"/api/ias/archives/{job.archive_id}/exports/{job.id}/download"
                if job.status == "complete" else None,
                "manifest_url": f"/api/ias/archives/{job.archive_id}/exports/{job.id}/manifest"
                if job.status == "complete" else None}

    def status(self, archive_id: str, job_id: str):
        with self.lock:
            return self._status(self._get(archive_id, job_id))

    def cancel(self, archive_id: str, job_id: str):
        with self.lock:
            job = self._get(archive_id, job_id)
            if job.status in {"queued", "running"}:
                job.stopped.set()
                job.phase = "cancelling"
            return self._status(job)

    def download(self, archive_id: str, job_id: str, *, manifest=False):
        with self.lock:
            job = self._get(archive_id, job_id)
            if job.status != "complete":
                raise HTTPException(409, "The export is not ready to download.")
            job.downloads += 1
            service = self

            class Download(FileResponse):
                async def __call__(self, scope, receive, send):
                    try:
                        await super().__call__(scope, receive, send)
                    finally:
                        with service.lock:
                            job.downloads -= 1

            return Download(self.root / (job.id + (".analysis.json" if manifest else ".csv")),
                            filename="ias-export.analysis.json" if manifest else "ias-export.csv",
                            media_type="application/json" if manifest else "text/csv",
                            headers={"cache-control": "no-store"})

    def _run(self, job: _Export):
        from .explorer_queries import _csv_rows, _prepare
        partial = self.root / (job.id + ".partial")
        manifest_partial = self.root / (job.id + ".analysis.partial")

        def stopped():
            return job.stopped.is_set()

        def progress(count):
            with self.lock:
                job.processed_points = count

        def source_progress(detail):
            with self.lock:
                job.processed_source_points = detail.get('source_points', 0)
                job.phase = detail.get('phase', 'processing')

        try:
            if stopped():
                raise _ExportStopped()
            with self.lock:
                job.status, job.phase = "running", "exporting"
            prepared = _prepare(job.archive, job.request)
            chunks = _csv_rows(job.archive, job.request, prepared, cancelled=stopped, progress=progress, manual_flags=job.manual_flags,
                **({'source_progress': source_progress} if job.request.analysis is not None else {}))
            since_disk_check = 4 * 1024 * 1024
            checksum, byte_count = sha256(), 0
            try:
                with partial.open("xb") as output:
                    for chunk in chunks:
                        if stopped():
                            raise _ExportStopped()
                        if since_disk_check >= 4 * 1024 * 1024:
                            if shutil.disk_usage(self.root).free < DISK_RESERVE_BYTES:
                                raise ValueError("Not enough temporary disk space for this export. Free space or select a smaller range.")
                            since_disk_check = 0
                        encoded = chunk.encode("utf-8")
                        output.write(encoded)
                        checksum.update(encoded)
                        byte_count += len(encoded)
                        since_disk_check += len(encoded)
            finally:
                chunks.close()
            if stopped():
                raise _ExportStopped()
            if (_archive_snapshot(job.archive.root)["fingerprint"] != job.fingerprint or
                    latest_revision(job.archive.root) != job.manual_flags.revision):
                raise ValueError("The archive changed during export. Wait for its writer to finish, then export again.")
            from .explorer_queries import csv_fields
            profile = job.request.analysis
            manifest = {
                "schema_version": 1, "producer": "IAS Explorer", "analysis_engine_version": ENGINE_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "archive": {"deployment_id": job.archive.config.archive.deployment_uuid,
                            "scientific_fingerprint": job.fingerprint},
                "source_configurations": {path.stem: path.read_text(encoding='utf-8')
                    for path in sorted((job.archive.root / 'revisions').glob('*.toml'))},
                "query": job.request.model_dump(mode='json', exclude={'query_id', 'analysis'}),
                "manual_flags": {**job.manual_flags.to_dict(), "version": MANUAL_FLAGS_VERSION},
                "analysis_profile": profile.model_dump(mode='json') if profile is not None else None,
                "analysis_profile_digest": profile_digest(profile) if profile is not None else None,
                "csv": {"sha256": checksum.hexdigest(), "bytes": byte_count, "rows": job.processed_points,
                        "columns": csv_fields(job.request, job.manual_flags)},
            }
            if profile is not None and profile.transformations:
                from .recipes import provenance
                from .replay import source_content
                manifest["transformations"] = provenance(profile)
                manifest["archive"]["source_content_sha256"] = source_content(job.archive, stopped)
            manifest_partial.write_text(json.dumps(manifest, indent=2, default=str, allow_nan=False) + '\n', encoding='utf-8')
            if (_archive_snapshot(job.archive.root)["fingerprint"] != job.fingerprint or
                    latest_revision(job.archive.root) != job.manual_flags.revision):
                raise ValueError("The archive changed while preparing its processing manifest. Export again when its writer is idle.")
            if stopped():
                raise _ExportStopped()
            with self.lock:
                partial.replace(self.root / (job.id + ".csv"))
                manifest_partial.replace(self.root / (job.id + ".analysis.json"))
                job.status, job.phase = "complete", "ready"
        except Exception as exc:
            with self.lock:
                if stopped() or isinstance(exc, _ExportStopped):
                    job.status, job.phase = "cancelled", "cancelled"
                else:
                    job.status, job.phase, job.error = "failed", "failed", str(exc)
        finally:
            partial.unlink(missing_ok=True)
            manifest_partial.unlink(missing_ok=True)
            with self.lock:
                job.finished = monotonic()


def create_export_router(resolve_archive: Callable[[str], Archive], cache_root: Path | None = None):
    service = ExportService(resolve_archive, cache_root)

    @asynccontextmanager
    async def lifespan(_app):
        yield
        # Stop cooperatively before waiting; no partial export is advertised.
        import anyio
        await anyio.to_thread.run_sync(service.close)

    router = APIRouter(prefix="/explorer/archives/{archive_id}/exports", tags=["CSV exports"], lifespan=lifespan)

    @router.post("", status_code=202)
    def start(archive_id: str, request: ExplorerQuery):
        return _guard(lambda: service.start(archive_id, request))

    @router.get("/{job_id}")
    def status(archive_id: str, job_id: str):
        return service.status(archive_id, job_id)

    @router.post("/{job_id}/cancel")
    def cancel(archive_id: str, job_id: str):
        return service.cancel(archive_id, job_id)

    @router.get("/{job_id}/download")
    def download(archive_id: str, job_id: str):
        return service.download(archive_id, job_id)

    @router.get("/{job_id}/manifest")
    def manifest(archive_id: str, job_id: str):
        return service.download(archive_id, job_id, manifest=True)

    return router
