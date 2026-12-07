"""Bounded, source-bound imports with recovery from committed archive records.

The JSON journal is a progress receipt, never a substitute for durable records.
Recovery builds a disposable disk index of matching provenance and verifies its
contiguous source prefix before appending. Scientific processing stays in the
ordinary archive writer.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
import csv
import hashlib
import io
import itertools
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tempfile
from typing import Any, Callable, Iterable

from . import storage
from .config import configuration_digest
from .parsers import iter_csv_records, make_parser

SERVICE_VERSION = 1
COUNTERS = ("parsed_records", "rejected_records", "invalid_fields", "missing_fields")


@dataclass(frozen=True)
class ImportSource:
    path: str | Path
    stream: str
    source_relative_path: str | None = None
    expected_sha256: str | None = None
    has_header: bool | None = None
    skip_blank_lines: bool = False
    exact_headers: tuple = ()
    physical_line_ordinals: bool = False
    profile_id: str | None = None


def _save(path: Path, value: dict) -> None:
    if path.is_symlink():
        raise ValueError("Import journal must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + ".pending")
    if pending.is_symlink():
        raise ValueError("Pending import journal must not be a symlink")
    with pending.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    pending.replace(path)


def _protect_sources(journal: Path, inputs: Path, sources: list[Path]) -> None:
    """Resolve every journal target before a writer or staging file is opened.

    Resolving parent symlinks handles aliases that a lexical path comparison
    misses. Device/inode identity additionally covers existing hard links,
    especially pending files opened with truncation by atomic publication.
    """
    source_paths = {source.resolve() for source in sources}
    source_inodes = {(stat.st_dev, stat.st_ino) for source in source_paths
                     for stat in (source.stat(),)}
    destinations = (journal, journal.with_name(journal.name + ".pending"),
                    inputs, inputs.with_name(inputs.name + ".pending"))
    for destination in destinations:
        try:
            resolved = destination.resolve()
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Unsafe import journal destination: {destination}") from exc
        if resolved in source_paths:
            raise ValueError(f"Import journal destination aliases a selected source: {destination}")
        try:
            stat = destination.stat()
        except FileNotFoundError:
            continue
        if (stat.st_dev, stat.st_ino) in source_inodes:
            raise ValueError(f"Import journal destination aliases a selected source: {destination}")


def _label(text: str) -> str:
    path = PurePosixPath(text)
    if (not text or "\\" in text or "\x00" in text or path.is_absolute()
            or any(part in {"", ".", ".."} for part in text.split("/"))):
        raise ValueError("Source identities must be safe relative POSIX paths")
    return text


def _headers(values: tuple) -> list[list[str]]:
    result = []
    for value in values:
        if isinstance(value, str):
            rows = list(csv.reader(io.StringIO(value), strict=True))
            if len(rows) != 1:
                raise ValueError("An exact header must contain one CSV record")
            result.append(rows[0])
        else:
            if not all(isinstance(field, str) for field in value):
                raise ValueError("Exact header fields must be text")
            result.append(list(value))
    return result


def _prepare(sources: Iterable[ImportSource], config) -> list[tuple[ImportSource, dict]]:
    selections = list(sources)
    if not selections:
        raise ValueError("Select at least one import source")
    if any(not isinstance(item, ImportSource) for item in selections):
        raise ValueError("Import sources must be ImportSource selections")
    paths = [Path(item.path).expanduser() for item in selections]
    common = Path(os.path.commonpath([str(path.resolve().parent) for path in paths]))
    prepared, identities = [], set()
    streams = config.streams()
    for item, original in zip(selections, paths):
        if original.is_symlink() or not original.is_file():
            raise ValueError(f"Source must be an ordinary file: {original}")
        path = original.resolve()
        if item.stream not in streams:
            raise ValueError(f"Unknown stream: {item.stream}")
        if item.has_header is not None and not isinstance(item.has_header, bool):
            raise ValueError("has_header must be a boolean or None")
        if not isinstance(item.skip_blank_lines, bool) or not isinstance(item.physical_line_ordinals, bool):
            raise ValueError("Source framing options must be boolean")
        parser = streams[item.stream].parser
        if parser.type != "csv" and (item.has_header is not None or item.skip_blank_lines or item.exact_headers or item.physical_line_ordinals):
            raise ValueError("Header and blank-line framing require CSV")
        label = _label(item.source_relative_path or path.relative_to(common).as_posix())
        identity = (label, item.stream)
        if identity in identities:
            raise ValueError(f"Source/stream pair selected more than once: {label} -> {item.stream}")
        identities.add(identity)
        digest = storage.digest_file(path)
        if item.expected_sha256 is not None and digest != item.expected_sha256:
            raise ValueError(f"Source changed since preflight: {label}")
        descriptor = {"source_relative_path": label, "sha256": digest,
                      "bytes": path.stat().st_size, "stream": item.stream,
                      "has_header": item.has_header, "skip_blank_lines": item.skip_blank_lines,
                      "exact_headers": _headers(item.exact_headers),
                      "physical_line_ordinals": item.physical_line_ordinals,
                      "profile_id": item.profile_id}
        prepared.append((ImportSource(**{**item.__dict__, "path": path}), descriptor))
    return prepared


def _records(item: ImportSource, descriptor: dict, parser_config, *, header_parser=None):
    """Yield complete logical payloads with the declared source ordinal basis."""
    header_config = parser_config.model_copy(update={"has_header": item.has_header}) if item.has_header is not None else parser_config
    header_parser = header_parser or make_parser(header_config)
    first, physical = True, 1
    exact = {tuple(row) for row in descriptor["exact_headers"]}
    with Path(item.path).open("rb") as source:
        if parser_config.type == "csv":
            iterator = iter_csv_records(source, parser_config.delimiter)
        elif parser_config.type == "binary":
            iterator = iter(lambda: source.read(parser_config.record_length), b"")
        else:
            iterator = iter(source.readline, b"")
        for logical, payload in enumerate(iterator, 1):
            ordinal = physical if item.physical_line_ordinals else logical
            physical += max(1, payload.count(b"\n"))
            if item.skip_blank_lines and not payload.strip():
                continue
            if exact:
                try:
                    rows = list(csv.reader(io.StringIO(payload.decode("utf-8-sig"), newline=""),
                                           delimiter=parser_config.delimiter, strict=True))
                    if len(rows) == 1 and tuple(rows[0]) in exact:
                        continue
                except (UnicodeError, csv.Error):
                    pass  # The scientific parser retains and diagnoses bad rows.
            if first:
                first = False
                if parser_config.type == "csv" and header_config.has_header and header_parser.is_header(payload):
                    continue
            yield ordinal, payload


def _index_durable(root: Path, import_id: str, descriptors: list[dict], digest: str, db) -> list[int]:
    """Index only this import on disk; never hold all acquisition IDs in RAM."""
    db.execute("CREATE TABLE durable(source_index INTEGER,ordinal INTEGER,payload_hash BLOB, PRIMARY KEY(source_index,ordinal)) WITHOUT ROWID")
    counts = [0] * len(descriptors)
    last_ordinals = [0] * len(descriptors)
    pending = []
    try:
        for path in storage.segment_paths(root):
            with storage.segment_connection(path) as segment:
                meta = dict(segment.execute("SELECT * FROM segment_meta").fetchone())
            for record in storage.iter_segment_records(root, path):
                provenance = record["source_provenance"]
                if isinstance(provenance, str):
                    provenance = json.loads(provenance)
                if not isinstance(provenance, dict):
                    raise ValueError("Record source provenance must be an object")
                if provenance.get("import_id") != import_id:
                    continue
                index = provenance.get("import_source_index")
                ordinal = provenance.get("ordinal")
                if (isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(descriptors)
                        or isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1):
                    raise ValueError("Invalid durable import source identity")
                source = descriptors[index]
                if (meta["config_digest"] != digest or meta["stream_key"] != source["stream"]
                        or provenance.get("source_relative_path") != source["source_relative_path"]
                        or provenance.get("sha256") != source["sha256"]
                        or provenance.get("profile_id") != source["profile_id"]):
                    raise ValueError("Durable import provenance differs from its frozen binding")
                if ordinal <= last_ordinals[index]:
                    raise ValueError("Duplicate or reordered durable source ordinal in import")
                last_ordinals[index] = ordinal
                pending.append((index, ordinal, hashlib.sha256(record["native_payload"]).digest()))
                counts[index] += 1
                if len(pending) == 1000:
                    db.executemany("INSERT INTO durable VALUES (?,?,?)", pending)
                    pending.clear()
        if pending:
            db.executemany("INSERT INTO durable VALUES (?,?,?)", pending)
        db.commit()
    except sqlite3.IntegrityError as exc:
        raise ValueError("Duplicate durable source ordinal in import") from exc
    return counts


def _prefixes(prepared, config, db, counts) -> tuple[list[int], Counter]:
    """Verify all existing source prefixes before writing any new acquisition."""
    totals, counters = [], Counter()
    streams = config.streams()
    for index, (item, descriptor) in enumerate(prepared):
        count = 0
        parser_config = streams[item.stream].parser
        parser = make_parser(parser_config.model_copy(update={"has_header": item.has_header}) if item.has_header is not None else parser_config)
        with closing(db.execute("SELECT ordinal,payload_hash FROM durable WHERE source_index=? ORDER BY ordinal", (index,))) as rows:
            expected = next(rows, None)
            for ordinal, payload in _records(item, descriptor, parser_config, header_parser=parser):
                if count < counts[index]:
                    if expected is None or expected[0] != ordinal or expected[1] != hashlib.sha256(payload).digest():
                        raise ValueError(f"Durable import is not a matching contiguous prefix: {descriptor['source_relative_path']}")
                    parsed = parser.parse(payload)
                    counters["parsed_records"] += int(parsed.valid)
                    counters["rejected_records"] += int(not parsed.valid)
                    counters["invalid_fields"] += sum(message.startswith("invalid_field:") for message in parsed.diagnostics)
                    counters["missing_fields"] += sum(value is None for value in parsed.fields.values()) if parsed.valid else 0
                    expected = next(rows, None)
                count += 1
        if count < counts[index] or expected is not None:
            raise ValueError(f"Durable source positions exceed original: {descriptor['source_relative_path']}")
        if counts[index] < count and any(counts[index + 1:]):
            raise ValueError("Durable import has a hole before a later source")
        totals.append(count)
    return totals, counters


def import_files(archive, sources: Iterable[ImportSource], *, journal_path: str | Path | None = None,
                 resume: bool = False, batch_size: int = 1000, retain_original: bool = True,
                 callback: Callable[[dict], None] | None = None, seal: bool = True,
                 verify: bool = True, writer_options: dict | None = None) -> dict:
    """Import complete files in bounded batches, optionally resume verified input.

    Callbacks run after committed batches and lifecycle transitions. ``record_count``
    is provisional inside an interrupted rotation; ``committed_records`` is a
    conservative receipt. Resume rebuilds actual progress from record provenance.
    Publisher sources may skip exact declared headers anywhere, with physical
    start-line ordinals; ordinary CSV sources use logical record ordinals.
    """
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 10000:
        raise ValueError("batch_size must be an integer from 1 to 10000")
    digest = configuration_digest((archive.root / "instruments.toml").read_bytes())
    prepared = _prepare(sources, archive.config)
    descriptors = [descriptor for _, descriptor in prepared]
    binding = {"version": SERVICE_VERSION, "configuration_digest": digest,
               "sources": descriptors, "retain_original": retain_original}
    import_id = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    journal_file = Path(journal_path) if journal_path is not None else storage.safe_path(archive.root, f"imports/{import_id}.json")
    journal_file = journal_file.expanduser().absolute()
    inputs_file = journal_file.with_name(journal_file.name + ".inputs.json")
    _protect_sources(journal_file, inputs_file, [Path(item.path) for item, _ in prepared])
    progress = [{"path": descriptor["source_relative_path"], "stream": item.stream,
                 "records": 0, "committed_records": 0, "status": "pending"}
                for item, descriptor in prepared]
    state = {"version": SERVICE_VERSION, "import_id": import_id, "binding": binding,
             "state": "preflight", "record_count": 0, "committed_records": 0,
             "completed_sources": 0, "sources": progress, "diagnostics": [],
             **{key: 0 for key in COUNTERS}}
    current = None

    def persist():
        # Source/configuration bindings are immutable and written once. A batch
        # checkpoint stays small even when an import selects thousands of files.
        receipt = {key: value for key, value in state.items() if key not in {"binding", "sources"}}
        receipt.update(inputs_file=inputs_file.name, source_count=len(progress))
        if current is not None:
            receipt["current_source"] = {"source_index": current, **progress[current]}
        _save(journal_file, receipt)

    def publish(stage: str, diagnostics=()):
        state["state"] = stage
        state["diagnostics"] = list(dict.fromkeys([*state["diagnostics"], *diagnostics]))[:100]
        persist()
        if callback is not None:
            event = {key: value for key, value in state.items() if key not in {"binding"}}
            event["sources"] = [dict(item) for item in progress]
            if current is not None:
                event.update(path=progress[current]["path"], stream=progress[current]["stream"],
                             source_index=current, source_records=progress[current]["records"],
                             source_committed_records=progress[current]["committed_records"])
            callback(event)

    with archive.writer(**(writer_options or {})) as writer:
        if writer.digest != digest:
            raise ValueError("Configuration changed during import preflight")
        if journal_file.exists():
            previous = json.loads(journal_file.read_text())
            if not resume:
                raise ValueError("Import journal already exists; use resume")
            frozen = json.loads(inputs_file.read_text()) if inputs_file.exists() else previous
            if frozen.get("binding") != binding or previous.get("import_id") != import_id:
                raise ValueError("Cannot resume: source, profile, configuration or framing changed")
        elif resume:
            raise ValueError("Cannot resume without the matching import journal")
        elif inputs_file.exists() and json.loads(inputs_file.read_text()).get("binding") != binding:
            raise ValueError("Import inputs differ from the existing frozen binding")
        if not inputs_file.exists():
            _save(inputs_file, {"version": SERVICE_VERSION, "import_id": import_id, "binding": binding})
        try:
            with tempfile.TemporaryDirectory(prefix="ias-import-recovery-") as temporary:
                with closing(sqlite3.connect(Path(temporary) / "durable.sqlite")) as index, index:
                    index.execute("PRAGMA journal_mode=OFF")
                    index.execute("PRAGMA synchronous=OFF")
                    counts = _index_durable(archive.root, import_id, descriptors, digest, index)
                    if not resume and any(counts):
                        raise ValueError("Matching durable import exists; restore its journal and resume")
                    if resume:
                        totals, counters = _prefixes(prepared, writer.config, index, counts)
                    else:
                        totals, counters = [None] * len(prepared), Counter()
            initial_count = sum(counts)
            state.update(record_count=initial_count, committed_records=initial_count)
            state.update({key: counters[key] for key in COUNTERS})
            publish("importing")
            for current, (item, descriptor) in enumerate(prepared):
                source_progress = progress[current]
                source_progress.update(records=counts[current], committed_records=counts[current], status="running")
                publish("importing")
                retained = None
                if retain_original:
                    retained = f"sources/{descriptor['sha256']}-{Path(item.path).name}"
                    destination = storage.safe_path(archive.root, retained)
                    if not destination.exists():
                        shutil.copyfile(item.path, destination)
                    if storage.digest_file(destination) != descriptor["sha256"]:
                        raise ValueError(f"Retained source checksum mismatch: {descriptor['source_relative_path']}")
                parser_config = writer.config.streams()[item.stream].parser
                if parser_config.type == "csv":
                    writer.parsers[item.stream] = make_parser(parser_config.model_copy(update={"has_header": item.has_header}) if item.has_header is not None else parser_config)
                records = iter(_records(item, descriptor, parser_config, header_parser=writer.parsers[item.stream]))
                for _ in range(counts[current]):
                    next(records)
                while chunk := list(itertools.islice(records, batch_size)):
                    if configuration_digest((archive.root / "instruments.toml").read_bytes()) != digest:
                        raise ValueError("Configuration changed during import")
                    diagnostics = []
                    with writer.batch():
                        for ordinal, payload in chunk:
                            provenance = {"import_id": import_id, "import_source_index": current,
                                          "source_relative_path": descriptor["source_relative_path"],
                                          "source_name": Path(item.path).name, "sha256": descriptor["sha256"],
                                          "ordinal": ordinal, "retained_path": retained,
                                          "source_ordinal_basis": "physical-start-line" if item.physical_line_ordinals else "logical-record",
                                          "profile_id": item.profile_id}
                            if item.has_header is not None or item.skip_blank_lines:
                                provenance["parser_overrides"] = {key: descriptor[key] for key in ("has_header", "skip_blank_lines") if descriptor[key] is not None}
                            result = writer.append(item.stream, payload, provenance=provenance)
                            state["record_count"] += 1
                            source_progress["records"] += 1
                            for key in COUNTERS:
                                state[key] += result.get(key, 0)
                            diagnostics.extend(result.get("diagnostics", []))
                    state["committed_records"] = state["record_count"]
                    source_progress["committed_records"] = source_progress["records"]
                    publish("importing", diagnostics)
                if storage.digest_file(Path(item.path)) != descriptor["sha256"]:
                    raise ValueError(f"Source changed during import: {descriptor['source_relative_path']}")
                if totals[current] is not None and source_progress["records"] != totals[current]:
                    raise ValueError("Source framing changed during recovery")
                source_progress["status"] = "completed"
                state["completed_sources"] += 1
                publish("importing")
            if seal:
                publish("sealing")
                writer.seal()
            if verify:
                publish("validating")
                state["validation"] = archive.validate()
                if not state["validation"]["valid"]:
                    raise ValueError("Imported archive failed structural validation")
            state["new_records"] = state["record_count"] - initial_count
            publish("complete" if seal and verify else "imported")
        except BaseException as exc:
            if current is not None:
                progress[current]["status"] = "interrupted" if not isinstance(exc, Exception) else "failed"
            state["state"] = "interrupted" if not isinstance(exc, Exception) else "failed"
            state["error"] = str(exc)
            persist()
            raise
    return {**state, "status": "completed" if state["state"] == "complete" else "imported",
            "records": state["record_count"], "journal_path": str(journal_file)}
