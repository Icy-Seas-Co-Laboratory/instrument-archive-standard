"""Portable, immutable retrieval profiles beside an archive's scientific data.

An atomic latest pointer selects a complete immutable revision. Profiles never
rewrite acquisition configurations, segments, source files, or archived flags.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .analysis import AnalysisProfile, ENGINE_VERSION, profile_digest, validate_profile
from .ingestion import WriterLock

PROFILE_ID = re.compile(r"[a-f0-9]{32}\Z")
REVISION = re.compile(r"[a-f0-9]{64}\Z")
MAX_PROFILE_BYTES = 2 * 1024 * 1024
# These engines share the version-one profile definition schema. Reading an
# older definition preserves its identity; executing or resaving it uses the
# current engine so historical retrieval semantics are never implied.
READABLE_PROFILE_ENGINES = frozenset({"tas-analysis-1", "tas-analysis-2"})


class SaveProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: AnalysisProfile
    profile_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def _identifier(value: str, expression: re.Pattern, description: str) -> str:
    if not isinstance(value, str) or expression.fullmatch(value) is None:
        raise ValueError(f"Invalid analysis {description}.")
    return value


def _directory(root: Path, parts: tuple[str, ...], *, create: bool = False) -> Path:
    """Reject internal links, including links that still point inside the archive."""
    candidate = root
    for part in parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("Analysis profiles cannot contain symbolic links.")
        if candidate.exists():
            if not candidate.is_dir():
                raise ValueError("An analysis profile directory is not a directory.")
        elif create:
            candidate.mkdir(mode=0o700)
    return candidate


def _json(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("Analysis profile files cannot be symbolic links.")
    if not path.is_file():
        raise HTTPException(404, "Analysis profile or revision was not found.")
    if path.stat().st_size > MAX_PROFILE_BYTES:
        raise ValueError("The analysis profile is too large.")
    try:
        value = json.loads(path.read_bytes())
    except (ValueError, UnicodeError) as exc:
        raise ValueError("The analysis profile contains invalid JSON.") from exc
    if not isinstance(value, dict):
        raise ValueError("The analysis profile must be a JSON object.")
    return value


def _atomic_json(path: Path, value: dict) -> None:
    data = (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("The analysis profile is too large.")
    temporary = path.with_name("." + uuid4().hex + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        # Persist the rename too on filesystems that support directory fsync.
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


class AnalysisProfileStore:
    def __init__(self, archive):
        self.archive = archive
        self.root = Path(archive.root).resolve()

    def _folder(self, profile_id: str, *, create: bool = False) -> Path:
        _identifier(profile_id, PROFILE_ID, "profile identifier")
        return _directory(self.root, ("analysis", "profiles", profile_id), create=create)

    def revision(self, profile_id: str, revision: str) -> dict:
        _identifier(revision, REVISION, "revision identifier")
        value = _json(self._folder(profile_id) / (revision + ".json"))
        required = {"id", "revision", "engine_version", "created_at", "profile", "source_archive"}
        if set(value) != required or value["id"] != profile_id or value["revision"] != revision:
            raise ValueError("Analysis revision identity does not match its stored path.")
        if not isinstance(value["engine_version"], str) or value["engine_version"] not in READABLE_PROFILE_ENGINES:
            raise ValueError("This analysis profile requires a different retrieval engine version.")
        profile = AnalysisProfile.model_validate(value["profile"])
        if profile_digest(profile, engine_version=value["engine_version"]) != revision:
            raise ValueError("Analysis revision content does not match its digest.")
        if not isinstance(value["created_at"], str) or not isinstance(value["source_archive"], dict):
            raise ValueError("Invalid analysis revision metadata.")
        return {**value, "profile": profile.model_dump(mode="json")}

    def latest(self, profile_id: str) -> dict:
        pointer = _json(self._folder(profile_id) / "latest.json")
        if set(pointer) != {"id", "revision"} or pointer.get("id") != profile_id:
            raise ValueError("Invalid analysis profile revision pointer.")
        return self.revision(profile_id, pointer["revision"])

    def list(self) -> list[dict]:
        parent = _directory(self.root, ("analysis", "profiles"))
        if not parent.exists():
            return []
        result = []
        for path in parent.iterdir():
            if path.is_symlink():
                raise ValueError("Analysis profiles cannot contain symbolic links.")
            if PROFILE_ID.fullmatch(path.name) and path.is_dir():
                # A crash before committing latest.json may leave an orphaned
                # immutable revision. It is not a published profile yet.
                if (path / "latest.json").exists():
                    result.append(self.latest(path.name))
        return sorted(result, key=lambda item: (item["profile"]["name"].casefold(), item["id"]))

    def save(self, request: SaveProfileRequest) -> dict:
        profile = validate_profile(self.archive, request.profile)
        profile_id = request.profile_id or uuid4().hex
        if request.profile_id is None and request.expected_revision is not None:
            raise ValueError("An expected revision requires an existing profile identifier.")
        # The writer lock also serializes separate processes and refuses a save
        # while acquisition/ingestion is changing the archive's configuration.
        if (self.root / ".writer.lock").is_symlink():
            raise ValueError("The archive writer lock cannot be a symbolic link.")
        try:
            lock = WriterLock(self.root)
        except ValueError as exc:
            raise HTTPException(409, "The archive has an active writer. Finish the import before saving an analysis profile.") from exc
        try:
            folder = self._folder(profile_id)
            pointer = folder / "latest.json"
            if request.profile_id is not None:
                current = self.latest(profile_id)
                if request.expected_revision is None:
                    raise HTTPException(409, "Supply the current revision before updating this analysis profile.")
                if current["revision"] != request.expected_revision:
                    raise HTTPException(409, "This analysis profile changed. Reload it before saving your edits.")
            elif pointer.exists():
                raise HTTPException(409, "The new analysis profile identifier already exists.")
            revision = profile_digest(profile)
            folder = self._folder(profile_id, create=True)
            destination = folder / (revision + ".json")
            if destination.exists():
                saved = self.revision(profile_id, revision)
            else:
                config = self.archive.config
                saved = {"id": profile_id, "revision": revision, "engine_version": ENGINE_VERSION,
                         "created_at": datetime.now(timezone.utc).isoformat(),
                         "source_archive": {"deployment_id": str(config.archive.deployment_uuid)},
                         "profile": profile.model_dump(mode="json")}
                _atomic_json(destination, saved)
            _atomic_json(folder / "latest.json", {"id": profile_id, "revision": revision})
            return saved
        finally:
            lock.close()


def create_analysis_profile_router(manager) -> APIRouter:
    router = APIRouter(prefix="/explorer/archives/{archive_id}", tags=["Analysis profiles"])

    @router.get("/transformations")
    def transformations(archive_id: str):
        from .transformations import catalog
        manager.open_archive(archive_id)
        return {"formulas": catalog()}

    @router.post("/transformations/validate")
    def validate_recipe(archive_id: str, profile: AnalysisProfile):
        validate_profile(manager.open_archive(archive_id), profile)
        return {"valid": True}


    @contextmanager
    def store(archive_id: str):
        with manager._archive_lock(archive_id):
            try:
                yield AnalysisProfileStore(manager.open_archive(archive_id))
            except PermissionError as exc:
                raise HTTPException(403, "This archive is read-only. Copy it to a writable location to save portable analysis profiles.") from exc
            except OSError as exc:
                if exc.errno in {errno.EACCES, errno.EPERM, errno.EROFS}:
                    raise HTTPException(403, "This archive is read-only. Copy it to a writable location to save portable analysis profiles.") from exc
                raise

    @router.get("/analysis-profiles")
    def profiles(archive_id: str):
        with store(archive_id) as profiles:
            return {"profiles": profiles.list()}

    @router.post("/analysis-profiles", status_code=201)
    def save(archive_id: str, request: SaveProfileRequest):
        with store(archive_id) as profiles:
            return profiles.save(request)

    @router.get("/analysis-profiles/{profile_id}/revisions/{revision}")
    def revision(archive_id: str, profile_id: str, revision: str):
        with store(archive_id) as profiles:
            return profiles.revision(profile_id, revision)

    return router
