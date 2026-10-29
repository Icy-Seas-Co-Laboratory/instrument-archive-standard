"""Public archive entry point, separating read-only queries from explicit writes."""
from __future__ import annotations

from pathlib import Path

from .query import QueryService
from . import defaults


class Archive(QueryService):
    @classmethod
    def create(cls, root: str | Path, configuration: str | Path, *, storage_layout: str | None = None) -> "Archive":
        from .ingestion import initialize
        return cls(initialize(root, configuration, storage_layout=storage_layout))

    def compact(self, destination: str | Path, **options) -> dict:
        """Create a verified archival snapshot without editing this archive."""
        from .optimization import optimize_archive
        return optimize_archive(self.root, destination, **options)

    def writer(self, *, segment_seconds: float = defaults.SEGMENT_SECONDS,
               max_segment_bytes: int = defaults.MAX_SEGMENT_BYTES):
        from .ingestion import ArchiveWriter
        return ArchiveWriter(self.root, segment_seconds=segment_seconds, max_segment_bytes=max_segment_bytes)

    def seal(self) -> None:
        with self.writer() as writer:
            writer.seal()

    def rebuild_index(self) -> int:
        from .storage import rebuild_index
        from .ingestion import WriterLock
        lock = WriterLock(self.root)
        try:
            return rebuild_index(self.root)
        finally:
            lock.close()

    def validate(self) -> dict:
        from .validation import validate_archive
        return validate_archive(self.root)
