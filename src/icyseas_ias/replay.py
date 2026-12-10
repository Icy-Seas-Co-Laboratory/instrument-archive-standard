"""Replay an exported transformation recipe against its identified archive snapshot."""
from __future__ import annotations

from hashlib import sha256

from . import storage
from .analysis import ENGINE_VERSION, profile_digest, validate_profile
from .explorer_management import _archive_snapshot
from .manual_flags import load_manual_flags
from .recipes import provenance


def source_content(archive, cancelled=None):
    """Identify the bytes used by retrieval independently of filesystem inode or path."""
    from .query import QueryCancelledError

    root = archive.root
    files = {"instruments.toml"}
    files.update(path.relative_to(root).as_posix() for path in (root / "revisions").glob("*.toml"))
    for info in storage.segment_candidates(root, None, None, None, "event"):
        path = storage.safe_path(root, info["path"])
        files.add(path.relative_to(root).as_posix())
        journal = path.with_name(path.name + "-wal")
        if journal.is_file() and journal.stat().st_size:
            files.add(journal.relative_to(root).as_posix())
    result = {}
    for name in sorted(files):
        digest = sha256()
        with storage.safe_path(root, name).open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                if cancelled and cancelled():
                    raise QueryCancelledError("Recipe snapshot cancelled")
                digest.update(chunk)
        result[name] = digest.hexdigest()
    return result


def replay_recipe(archive, manifest, *, cancelled=None, progress=None):
    """Yield the recorded recipe's full-resolution rows or reject a mismatch."""
    expected_profile = manifest.get("analysis_profile")
    if not isinstance(expected_profile, dict) or not expected_profile.get("transformations"):
        raise ValueError("The manifest does not contain a transformation recipe")
    profile = validate_profile(archive, expected_profile)
    if (manifest.get("analysis_engine_version") != ENGINE_VERSION or
            manifest.get("transformations") != provenance(profile) or
            manifest.get("analysis_profile_digest") != profile_digest(profile)):
        raise ValueError("The recorded transformation implementation or recipe is unavailable")
    expected_archive = manifest.get("archive", {})
    fingerprint = _archive_snapshot(archive.root)["fingerprint"]
    expected_content = expected_archive.get("source_content_sha256")
    review_revision = manifest.get("manual_flags", {}).get("revision")

    def check_snapshot():
        if (str(expected_archive.get("deployment_id")) != str(archive.config.archive.deployment_uuid) or
                fingerprint != _archive_snapshot(archive.root)["fingerprint"] or
                review_revision != load_manual_flags(archive.root).revision):
            raise ValueError("The recorded archive or manual review revision is unavailable")

    check_snapshot()
    if not expected_content or source_content(archive, cancelled) != expected_content:
        raise ValueError("The recorded scientific source bytes are unavailable")
    check_snapshot()
    query = manifest.get("query", {})
    options = {key: query[key] for key in ("channels", "mode", "start", "end", "timestamp", "step_seconds")
               if query.get(key) is not None}
    for key in ("start", "end", "timestamp"):
        value = options.get(key)
        if isinstance(value, str) and value.removeprefix("-").isdigit():
            options[key] = int(value)
    if options.get("mode") == "latest" and "timestamp" not in options:
        raise ValueError("The manifest does not pin the timestamp for the latest query")
    yield from archive.iter_processed(profile, **options, include_untimed=True,
                                      cancelled=cancelled, progress=progress)
    check_snapshot()
