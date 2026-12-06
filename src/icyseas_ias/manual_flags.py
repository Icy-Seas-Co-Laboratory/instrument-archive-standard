"""Audited, portable manual interval flags without rewriting acquisitions."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from threading import RLock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .ingestion import WriterLock
from .timeutil import MIN_NS, MAX_NS, parse_ns

MANUAL_FLAGS_VERSION = "tas-manual-flags-1"
MAX_FLAGS = 10_000
MAX_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"[a-f0-9]{32}\Z")
_REVISION = re.compile(r"[a-f0-9]{64}\Z")
_CACHE = OrderedDict()
_CACHE_LOCK = RLock()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


EMPTY_REVISION = sha256(_canonical({"version": MANUAL_FLAGS_VERSION, "flags": []})).hexdigest()


def _instant(value, *, end=False):
    if isinstance(value, bool):
        raise ValueError("Manual flag times require exact nanoseconds or ISO timestamps with an offset")
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value):
        value = int(value)
    if end and isinstance(value, int) and value == MAX_NS + 1:
        return value
    return parse_ns(value)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class FlagRequest(_Strict):
    start: str | int
    end: str | int
    channels: list[str] = Field(min_length=1, max_length=1000)
    flag: Literal[3, 4]
    reason: str = Field(min_length=1, max_length=4000)
    reviewer: str | None = Field(default=None, max_length=200)
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("flag", mode="before")
    @classmethod
    def integer_flag(cls, value):
        if type(value) is not int:
            raise ValueError("Manual quality flags must be integer codes 3 or 4")
        return value

    @field_validator("start", "end", mode="before")
    @classmethod
    def exact_input(cls, value):
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError("Manual flag times cannot be floating point")
        return value

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value):
        if not value.strip():
            raise ValueError("A reason is required for a scientific manual flag")
        return value.strip()

    @field_validator("reviewer")
    @classmethod
    def clean_reviewer(cls, value):
        return value.strip() or None if value is not None else None

    @field_validator("channels")
    @classmethod
    def unique_channels(cls, value):
        if len(value) != len(set(value)) or any(not key or len(key) > 512 for key in value):
            raise ValueError("Choose unique, valid target channels")
        return sorted(value)

    @model_validator(mode="after")
    def interval(self):
        if _instant(self.start) >= _instant(self.end, end=True):
            raise ValueError("Manual flag start must precede end; intervals are start-inclusive/end-exclusive")
        return self


class RetractRequest(_Strict):
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=4000)
    reviewer: str | None = Field(default=None, max_length=200)
    _reason = field_validator("reason")(FlagRequest.meaningful_reason.__func__)
    _reviewer = field_validator("reviewer")(FlagRequest.clean_reviewer.__func__)


class _Record(_Strict):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    start_ns: str = Field(pattern=r"^-?\d+$")
    end_ns: str = Field(pattern=r"^-?\d+$")
    channels: list[str] = Field(min_length=1, max_length=1000)
    flag: Literal[3, 4]
    reason: str = Field(min_length=1, max_length=4000)
    reviewer: str | None = Field(max_length=200)
    created_at: str
    updated_at: str
    active: bool
    _flag = field_validator("flag", mode="before")(FlagRequest.integer_flag.__func__)

    @model_validator(mode="after")
    def valid(self):
        start, end = int(self.start_ns), int(self.end_ns)
        if not MIN_NS <= start < end <= MAX_NS + 1:
            raise ValueError("Manual flag bounds are invalid")
        if len(set(self.channels)) != len(self.channels) or any(not value or len(value) > 512 for value in self.channels):
            raise ValueError("Manual flag channels are invalid")
        if not self.reason.strip():
            raise ValueError("Manual flag reason is missing")
        for value in (self.created_at, self.updated_at):
            stamp = datetime.fromisoformat(value)
            if stamp.utcoffset() is None:
                raise ValueError("Manual flag audit timestamps require a UTC offset")
        return self


def _folder(root, *, create=False):
    path = Path(root).resolve()
    for name in ("analysis", "manual-flags"):
        path = path / name
        if path.is_symlink():
            raise ValueError("Manual flag metadata cannot contain symbolic links")
        if path.exists() and not path.is_dir():
            raise ValueError("Manual flag metadata path is not a directory")
        if create and not path.exists():
            path.mkdir(mode=0o700)
    return path


def _json(path):
    if path.is_symlink():
        raise ValueError("Manual flag metadata cannot contain symbolic links")
    if not path.is_file():
        raise HTTPException(404, "The manual flag revision was not found")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Manual flag metadata exceeds its size limit")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("Manual flag metadata must be an object")
    return value


def _write(path, value):
    data = _canonical(value) + b"\n"
    if len(data) > MAX_BYTES:
        raise ValueError("Manual flag metadata exceeds its size limit")
    temporary = path.with_name("." + uuid4().hex + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def latest_revision(root) -> str:
    path = _folder(root) / "head.json"
    if path.is_symlink():
        raise ValueError("The manual flag head cannot be a symbolic link")
    if not path.exists():
        return EMPTY_REVISION
    value = _json(path)
    if set(value) != {"revision"} or not isinstance(value["revision"], str) or not _REVISION.fullmatch(value["revision"]):
        raise ValueError("The manual flag revision pointer is invalid")
    return value["revision"]


class _IntervalNode:
    __slots__ = ("center", "starts", "by_start", "ends", "by_end", "left", "right")

    def __init__(self, records):
        self.center = sorted(int(row["start_ns"]) for row in records)[len(records) // 2]
        left, right, crossing = [], [], []
        for row in records:
            if int(row["end_ns"]) <= self.center:
                left.append(row)
            elif int(row["start_ns"]) > self.center:
                right.append(row)
            else:
                crossing.append(row)
        self.by_start = sorted(crossing, key=lambda row: (int(row["start_ns"]), row["id"]))
        self.starts = [int(row["start_ns"]) for row in self.by_start]
        self.by_end = sorted(crossing, key=lambda row: (int(row["end_ns"]), row["id"]))
        self.ends = [int(row["end_ns"]) for row in self.by_end]
        self.left = _IntervalNode(left) if left else None
        self.right = _IntervalNode(right) if right else None

    def matching(self, timestamp):
        if timestamp < self.center:
            result = self.by_start[:bisect_right(self.starts, timestamp)]
            return result + (self.left.matching(timestamp) if self.left else [])
        result = self.by_end[bisect_right(self.ends, timestamp):]
        return result + (self.right.matching(timestamp) if self.right else [])

    def overlapping(self, start, end):
        if end <= self.center:
            result = self.by_start[:bisect_left(self.starts, end)]
            return result + (self.left.overlapping(start, end) if self.left else [])
        if start > self.center:
            result = self.by_end[bisect_right(self.ends, start):]
            return result + (self.right.overlapping(start, end) if self.right else [])
        return (self.by_start + (self.left.overlapping(start, end) if self.left else [])
                + (self.right.overlapping(start, end) if self.right else []))


class ManualFlagSnapshot:
    """An immutable revision with indexed interval matching and defensive output."""
    __slots__ = ("_revision", "_flags", "_indexes")

    def __init__(self, revision=EMPTY_REVISION, flags=()):
        self._revision = revision
        self._flags = tuple(deepcopy(flags))
        channels = {}
        for row in self._flags:
            if row["active"]:
                for channel in row["channels"]:
                    channels.setdefault(channel, []).append(row)
        self._indexes = {key: _IntervalNode(rows) for key, rows in channels.items()}

    @property
    def revision(self):
        return self._revision

    @property
    def flags(self):
        return deepcopy(list(self._flags))

    @property
    def has_flags(self):
        """Whether this revision contains any active interval flags."""
        return bool(self._indexes)

    def to_dict(self):
        return {"revision": self.revision, "flags": self.flags}

    def matching(self, channel, timestamp):
        if timestamp is None or channel not in self._indexes:
            return []
        timestamp = _instant(timestamp)
        return deepcopy(sorted(self._indexes[channel].matching(timestamp), key=lambda row: row["id"]))

    def overlapping(self, channel, start, end):
        """Active flags intersecting a half-open interval, including unsampled periods."""
        if channel not in self._indexes or start is None or end is None:
            return []
        start, end = _instant(start), _instant(end, end=True)
        if start >= end:
            return []
        return deepcopy(sorted(self._indexes[channel].overlapping(start, end), key=lambda row: row["id"]))

    def apply(self, row, channel, timefield="event_time_ns"):
        matching = self.matching(channel, row.get(timefield))
        if not matching:
            return dict(row)
        result = dict(row)
        manual = max(item["flag"] for item in matching)
        result.setdefault("original_qc", row.get("qc"))
        result.setdefault("original_qc_results", deepcopy(row.get("qc_results", {})))
        result.update(manual_qc=manual, manual_flags=matching, manual_flags_revision=self.revision)
        flags = [row.get("qc"), manual]
        result["qc"] = next(value for value in (9, 4, 3, 2, 1) if value in flags)
        tests = deepcopy(row.get("qc_results") or {})
        if isinstance(tests, str):
            tests = json.loads(tests)
        if not isinstance(tests, dict):
            raise ValueError("Observation quality results must be an object")
        tests["manual_interval"] = {"flag": manual, "reason": "; ".join(dict.fromkeys(item["reason"] for item in matching)),
                                    "flag_ids": [item["id"] for item in matching]}
        result["qc_results"] = tests
        if result["qc"] in (3, 4, 9):
            result["usable"] = False
        return result


def _payload(root, revision):
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise ValueError("The manual flag revision identity is invalid")
    folder = _folder(root)
    path = folder / (revision + ".json")
    value = _json(path)
    required = {"schema_version", "version", "previous_revision", "event", "flags"}
    if set(value) != required or value["schema_version"] != 1 or value["version"] != MANUAL_FLAGS_VERSION:
        raise ValueError("Unknown manual flag snapshot schema or version")
    if sha256(_canonical(value)).hexdigest() != revision:
        raise ValueError("Manual flag revision content does not match its digest")
    if not isinstance(value["previous_revision"], str) or not _REVISION.fullmatch(value["previous_revision"]):
        raise ValueError("Invalid previous manual flag revision")
    if not isinstance(value["flags"], list) or len(value["flags"]) > MAX_FLAGS:
        raise ValueError("Invalid manual flag record list")
    records = [_Record.model_validate(row).model_dump() for row in value["flags"]]
    if len({row["id"] for row in records}) != len(records):
        raise ValueError("Duplicate manual flag record identity")
    event = value["event"]
    if not isinstance(event, dict) or set(event) != {"operation", "flag_id", "at", "reviewer", "reason", "before", "after"}:
        raise ValueError("Invalid manual flag audit event")
    if event["operation"] not in {"create", "revise", "retract"} or not isinstance(event["flag_id"], str) or not _ID.fullmatch(event["flag_id"]):
        raise ValueError("Invalid manual flag audit operation")
    after = _Record.model_validate(event["after"]).model_dump()
    if after["id"] != event["flag_id"] or after not in records:
        raise ValueError("Manual flag audit event does not match its snapshot")
    if event["before"] is not None:
        before = _Record.model_validate(event["before"]).model_dump()
        if before["id"] != after["id"]:
            raise ValueError("Manual flag audit identities differ")
    if ((event["operation"] == "create") != (event["before"] is None)
            or (event["operation"] == "retract") == after["active"]):
        raise ValueError("Manual flag audit operation does not match the record state")
    if event["reviewer"] is not None and (not isinstance(event["reviewer"], str) or len(event["reviewer"]) > 200):
        raise ValueError("Invalid manual flag audit reviewer")
    if not isinstance(event["reason"], str) or not event["reason"].strip() or len(event["reason"]) > 4000:
        raise ValueError("Manual flag audit reason is missing")
    if not isinstance(event["at"], str):
        raise ValueError("Invalid manual flag audit time")
    stamp = datetime.fromisoformat(event["at"])
    if stamp.utcoffset() is None:
        raise ValueError("Manual flag audit time requires an offset")
    value["flags"] = records
    return value


def load_manual_flags(root, revision: str | None = None) -> ManualFlagSnapshot:
    root = Path(root).resolve()
    revision = latest_revision(root) if revision is None else revision
    if revision == EMPTY_REVISION:
        return ManualFlagSnapshot()
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise ValueError("The manual flag revision identity is invalid")
    path = _folder(root) / (revision + ".json")
    if path.is_symlink():
        raise ValueError("Manual flag revisions cannot be symbolic links")
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise HTTPException(404, "The manual flag revision was not found") from exc
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    key = str(root), revision
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _CACHE.move_to_end(key)
            return cached[1]
    value = _payload(root, revision)
    snapshot = ManualFlagSnapshot(revision, value["flags"])
    with _CACHE_LOCK:
        _CACHE[key] = stamp, snapshot
        _CACHE.move_to_end(key)
        while len(_CACHE) > 32:
            _CACHE.popitem(last=False)
    return snapshot


class ManualFlagStore:
    def __init__(self, archive):
        self.archive = archive
        self.root = Path(archive.root).resolve()

    def snapshot(self):
        return load_manual_flags(self.root).to_dict()

    def history(self, flag_id):
        if not isinstance(flag_id, str) or not _ID.fullmatch(flag_id):
            raise ValueError("Invalid manual flag identifier")
        revision = latest_revision(self.root)
        events, visited = [], set()
        while revision != EMPTY_REVISION:
            if revision in visited or len(visited) > 100_000:
                raise ValueError("Manual flag history is cyclic or too long")
            visited.add(revision)
            payload = _payload(self.root, revision)
            if payload["event"]["flag_id"] == flag_id:
                events.append({"revision": revision, "previous_revision": payload["previous_revision"], **payload["event"]})
            revision = payload["previous_revision"]
        if not events:
            raise HTTPException(404, "The manual flag was not found")
        return {"id": flag_id, "history": list(reversed(events))}

    def save(self, request: FlagRequest, flag_id=None):
        known = {row["key"] for row in self.archive.channels()}
        if set(request.channels) - known:
            raise ValueError("Unknown manual flag target channels: " + ", ".join(sorted(set(request.channels) - known)))
        return self._change(request, flag_id, "revise" if flag_id is not None else "create")

    def retract(self, flag_id, request: RetractRequest):
        return self._change(request, flag_id, "retract")

    def _change(self, request, flag_id, operation):
        if flag_id is not None and (not isinstance(flag_id, str) or not _ID.fullmatch(flag_id)):
            raise ValueError("Invalid manual flag identifier")
        if (self.root / '.writer.lock').is_symlink():
            raise ValueError("The archive writer lock cannot be a symbolic link")
        try:
            lock = WriterLock(self.root)
        except ValueError as exc:
            raise HTTPException(409, "Finish the active import before editing manual flags") from exc
        try:
            current = load_manual_flags(self.root)
            if request.expected_revision != current.revision:
                raise HTTPException(409, "Manual flags changed. Reload them before saving this edit")
            flags = current.flags
            before = next((row for row in flags if row['id'] == flag_id), None)
            if operation != 'create' and before is None:
                raise HTTPException(404, "The manual flag was not found")
            if operation == 'retract' and not before['active']:
                raise HTTPException(409, "This manual flag has already been retracted")
            if operation == 'create' and len(flags) >= MAX_FLAGS:
                raise ValueError("The archive has reached its manual flag record limit")
            now = datetime.now(timezone.utc).isoformat()
            if operation == 'retract':
                after = {**before, 'active': False, 'updated_at': now}
            else:
                after = {'id': flag_id or uuid4().hex, 'start_ns': str(_instant(request.start)),
                         'end_ns': str(_instant(request.end, end=True)), 'channels': request.channels,
                         'flag': request.flag, 'reason': request.reason, 'reviewer': request.reviewer,
                         'created_at': before['created_at'] if before else now, 'updated_at': now, 'active': True}
            flags = sorted([row for row in flags if row['id'] != after['id']] + [after], key=lambda row: row['id'])
            event = {'operation': operation, 'flag_id': after['id'], 'at': now, 'reviewer': request.reviewer,
                     'reason': request.reason, 'before': before, 'after': after}
            payload = {'schema_version': 1, 'version': MANUAL_FLAGS_VERSION,
                       'previous_revision': current.revision, 'event': event, 'flags': flags}
            revision = sha256(_canonical(payload)).hexdigest()
            folder = _folder(self.root, create=True)
            destination = folder / (revision + '.json')
            if destination.exists() or destination.is_symlink():
                raise ValueError("The new immutable manual flag revision already exists")
            _write(destination, payload)
            _write(folder / 'head.json', {'revision': revision})
            return {'revision': revision, 'flag': deepcopy(after), 'flags': deepcopy(flags)}
        finally:
            lock.close()


def create_manual_flag_router(manager):
    router = APIRouter(prefix='/explorer/archives/{archive_id}/manual-flags', tags=['Manual quality intervals'])

    @contextmanager
    def store(archive_id):
        with manager._archive_lock(archive_id):
            try:
                yield ManualFlagStore(manager.open_archive(archive_id))
            except OSError as exc:
                if isinstance(exc, PermissionError) or exc.errno in {errno.EACCES, errno.EPERM, errno.EROFS}:
                    raise HTTPException(403, 'This archive is read-only. Copy it to a writable location before editing manual flags') from exc
                raise

    @router.get('')
    def flags(archive_id: str):
        with store(archive_id) as selected:
            return selected.snapshot()

    @router.post('', status_code=201)
    def create(archive_id: str, request: FlagRequest):
        with store(archive_id) as selected:
            return selected.save(request)

    @router.patch('/{flag_id}')
    def revise(archive_id: str, flag_id: str, request: FlagRequest):
        with store(archive_id) as selected:
            return selected.save(request, flag_id)

    @router.post('/{flag_id}/retract')
    def retract(archive_id: str, flag_id: str, request: RetractRequest):
        with store(archive_id) as selected:
            return selected.retract(flag_id, request)

    @router.get('/{flag_id}/history')
    def history(archive_id: str, flag_id: str):
        with store(archive_id) as selected:
            return selected.history(flag_id)

    return router
