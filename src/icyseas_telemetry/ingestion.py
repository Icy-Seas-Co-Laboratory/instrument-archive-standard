"""A single local writer: files and live envelopes use exactly the same pipeline."""
from __future__ import annotations

import base64
import csv
import json
import itertools
import math
import os
from pathlib import Path
import shutil
import sqlite3
from contextlib import contextmanager, nullcontext
from typing import Any
from uuid import uuid4

from . import defaults, storage
from .calibration import apply
from .config import configuration_digest, parse_config
from .identities import check_identity_history
from .parsers import iter_csv_records, make_parser
from .qc import QCProcessor
from .timeutil import ensure_ns, now_ns, parse_ns


class WriterLock:
    """OS advisory lock released on close or process exit, including crashes."""
    def __init__(self, root: Path):
        self.file = storage.safe_path(root, ".writer.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                self.file.write(b"0")
                self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise ValueError("Archive already has a writer") from exc

    def close(self) -> None:
        self.file.close()


def initialize(root: str | Path, configuration: str | Path, *, storage_layout: str | None = None) -> Path:
    root = Path(root).resolve()
    data = Path(configuration).read_bytes()
    config = parse_config(data)
    layout = storage_layout or ('compact' if config.archive.version == '0.2.0' else 'legacy')
    if layout not in ('compact', 'legacy'):
        raise ValueError('storage_layout must be compact or legacy')
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Archive destination must be empty")
    for directory in ("revisions", "streams", "sources"):
        (root / directory).mkdir()
    (root / "instruments.toml").write_bytes(data)
    (root / "revisions" / f"{configuration_digest(data)}.toml").write_bytes(data)
    (root / 'format.json').write_text(json.dumps({'version': '0.2.0' if layout == 'compact' else '0.1.0',
        'live_layout': layout, 'qc': 'sample-local-on-read-v1' if layout == 'compact' else 'stored-v0.1'}) + '\n')
    storage.rebuild_index(root)
    return root


class ArchiveWriter:
    """One transaction per append, or grouped commits inside batch().

    Call seal() for a portable finalized deployment. Acquisition order is retained
    independently from device timestamps. Temporal QC is replayed from committed
    samples on restart, so segment rotation and process restarts have equal results.
    """
    def __init__(self, root: str | Path, *, segment_seconds: float = defaults.SEGMENT_SECONDS,
                 max_segment_bytes: int = defaults.MAX_SEGMENT_BYTES):
        self.root = Path(root).resolve()
        if segment_seconds <= 0 or not math.isfinite(segment_seconds) or max_segment_bytes <= 0:
            raise ValueError("Segment limits must be positive and finite")
        self.lock = WriterLock(self.root)
        self.active: dict[str, tuple[Path, sqlite3.Connection, int]] = {}
        self.segment_seconds = segment_seconds
        self.max_segment_bytes = max_segment_bytes
        self.closed = False
        self._batching = False
        self._dirty: set[str] = set()
        self._catalog_infos: dict[Path, dict] = {}
        try:
            self._load()
            self._resume()
        except Exception:
            self.close()
            raise

    def _load(self) -> None:
        data = storage.safe_path(self.root, "instruments.toml").read_bytes()
        self.config = parse_config(data)
        self.digest = configuration_digest(data)
        marker = self.root / 'format.json'
        self.storage_layout = json.loads(marker.read_text()).get('live_layout', 'legacy') if marker.exists() else 'legacy'
        if self.storage_layout not in ('compact', 'legacy'):
            raise ValueError('Unsupported archive storage layout')
        for revision in storage.safe_path(self.root, "revisions").glob("*.toml"):
            check_identity_history(self.config, storage.load_revision(self.root, revision.stem))
        snapshot = storage.safe_path(self.root, f"revisions/{self.digest}.toml")
        if snapshot.exists():
            if snapshot.read_bytes() != data:
                raise ValueError("Configuration revision snapshot differs from its digest")
        else:
            with snapshot.open("xb") as file:
                file.write(data)
        # These mappings are immutable for a configuration revision. Rebuilding
        # them for every sample becomes costly for large publisher schemas.
        self._streams = self.config.streams()
        self._channels = self.config.channels()
        self._instruments = {stream.key: instrument for instrument in self.config.instruments
                             for stream in instrument.streams}
        self._native_types = {}
        for key, stream in self._streams.items():
            types = dict(stream.parser.types)
            types.update({field.name: field.type + ("_array" if field.count > 1 else "")
                          for field in stream.parser.fields})
            self._native_types[key] = types
        self.parsers = {key: make_parser(stream.parser) for key, stream in self._streams.items()}
        self.qc = QCProcessor()
        self.numbers = {key: 0 for key in self.parsers}
        self.last_acquisition_ns = 0

    def _resume(self) -> None:
        # Replay in acquisition order, never event-time order. Data themselves
        # are not reprocessed or rewritten; this restores only causal state.
        segments = []
        for path in storage.segment_paths(self.root):
            with storage.segment_connection(path) as db:
                meta = dict(db.execute("SELECT * FROM segment_meta").fetchone())
            segments.append((meta["created_time_ns"], path, meta))
        for _, path, meta in sorted(segments):
            sidecar = storage.safe_path(self.root, path.relative_to(self.root).as_posix() + ".sha256")
            if meta["sealed"] and not sidecar.exists():
                # A process can exit between the seal transaction and writing
                # its checksum. Recover this incomplete finalization, but never
                # overwrite a checksum already published in the catalog.
                expected = None
                catalog = storage.safe_path(self.root, "catalog.sqlite")
                if catalog.exists():
                    with storage.connect_read(catalog) as index:
                        entry = index.execute("SELECT checksum FROM segments WHERE path=?", (path.relative_to(self.root).as_posix(),)).fetchone()
                        expected = entry[0] if entry else None
                if expected:
                    if storage.digest_file(path) != expected:
                        raise ValueError(f"Sealed segment checksum mismatch: {path.name}")
                    sidecar.write_text(expected + "\n")
                else:
                    self._seal_path(path)
            key = meta["stream_key"]
            with storage.segment_connection(path) as db:
                if path.suffix == '.parquet':
                    from .columnar import parquet_metadata
                    maximum = parquet_metadata(path)['acquisition']
                else:
                    maximum = db.execute("SELECT MAX(acquisition_number),MAX(acquisition_time_ns) FROM records").fetchone()
                self.numbers[key] = max(self.numbers.get(key, 0), maximum[0] or 0)
                self.last_acquisition_ns = max(self.last_acquisition_ns, maximum[1] or 0)
                from .compact import is_compact
                if meta["config_digest"] == self.digest and key in self.parsers and not is_compact(db):
                    for record in db.execute("SELECT * FROM records ORDER BY acquisition_number"):
                        self.parsers[key].parse(record["native_payload"], event_time_ns=record["event_time_ns"])
                        for sample in db.execute("SELECT * FROM samples WHERE record_id=?", (record["record_id"],)):
                            row = dict(sample)
                            self.qc.evaluate(self._channels[row["channel_key"]], storage.decode_value(row), sample["event_time_ns"])
                elif meta['config_digest'] == self.digest and key in self.parsers and self._streams[key].parser.type == 'nmea':
                    for record in storage.iter_segment_records(self.root, path):
                        self.parsers[key].parse(record['native_payload'], event_time_ns=record['event_time_ns'])
            if not meta["sealed"]:
                if meta["config_digest"] != self.digest or key not in self.parsers:
                    self._seal_path(path)
                elif key in self.active:
                    raise ValueError(f"Multiple active segments for {key}; validate archive")
                else:
                    db = self._writer_db(path)
                    self.active[key] = (path, db, meta["acquisition_started_ns"])
            info = storage.segment_info(self.root, path)
            if not meta["sealed"] and key in self.active:
                self._catalog_infos[path] = info
            storage.update_catalog(self.root, path, info=info)

    @staticmethod
    def _writer_db(path: Path) -> sqlite3.Connection:
        db = sqlite3.connect(path)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _refresh(self) -> None:
        data = storage.safe_path(self.root, "instruments.toml").read_bytes()
        if configuration_digest(data) != self.digest:
            # Validate before sealing anything or accepting data under a revision.
            new_config = parse_config(data)
            check_identity_history(new_config, self.config)
            self.seal()
            self._load()
            self._resume()

    @contextmanager
    def batch(self):
        """Group appends into transactions and publish their catalog once.

        Configuration is refreshed at entry and remains fixed for this batch.
        A rotation commits and seals that segment before creating its successor.
        Thus the rollback boundary is each segment, not a cross-file transaction.
        Any failure closes the writer and discards pending rows and causal state;
        reopening restores parser/QC state from the retained committed history.
        Keep contexts bounded (for example, 1,000 records) for modest memory use
        and a small recovery window. Nested batches are not supported.
        """
        if self.closed:
            raise ValueError("Writer is closed")
        if self._batching:
            raise ValueError("Nested writer batches are not supported")
        try:
            self._refresh()
            self._batching = True
            yield self
            if self.closed:
                raise ValueError("Writer was closed during a batch")
            for key in list(self._dirty):
                self._commit_active(key)
        except BaseException:
            self.close()
            raise
        finally:
            self._batching = False

    def _commit_active(self, key: str) -> None:
        path, db, _ = self.active[key]
        db.commit()
        storage.update_catalog(self.root, path, info=self._catalog_infos[path])
        self._dirty.discard(key)

    def _segment(self, key: str, acquisition_ns: int) -> tuple[Path, sqlite3.Connection]:
        if key in self.active:
            path, db, began = self.active[key]
            # Logical pages include pending writes. File/WAL sizes alone miss
            # records still inside a batch and can prevent size-based rotation.
            size = (db.execute("PRAGMA page_count").fetchone()[0]
                    * db.execute("PRAGMA page_size").fetchone()[0])
            if acquisition_ns - began >= int(self.segment_seconds * 1e9) or size >= self.max_segment_bytes:
                self._seal_active(key)
        if key not in self.active:
            stream = self._streams[key]
            instrument = self._instruments[key]
            directory = storage.safe_path(self.root, f"streams/{key}")
            directory.mkdir(exist_ok=True)
            paths = [p for p in directory.iterdir() if p.suffix in ('.sqlite', '.parquet')]
            number = max((int(p.stem) for p in paths), default=0) + 1
            path = storage.safe_path(self.root, f"streams/{key}/{number:06d}.sqlite")
            db = self._writer_db(path)
            if self.storage_layout == 'compact':
                from .compact import create_schema
                create_schema(db, self.config, key)
            else:
                db.executescript(storage.SCHEMA)
            with db:
                db.execute("INSERT INTO segment_meta VALUES (?,?,?,?,?,?,?,?,?,?,?)", (str(uuid4()), key, str(stream.uuid), instrument.key, str(instrument.device_uuid), str(instrument.installation_uuid), self.digest, now_ns(), acquisition_ns, 0, storage.VERSION))
            self.active[key] = (path, db, acquisition_ns)
            self._catalog_infos[path] = storage.segment_info(self.root, path)
        path, db, _ = self.active[key]
        return path, db

    def append(self, stream: str, payload: bytes | str, *, event_time_ns: int | str | None = None,
               receive_time_ns: int | str | None = None, source_timestamp: Any = None,
               source_sequence: int | None = None, timestamp_basis: str | None = None,
               timestamp_uncertainty_ns: int | None = None, provenance: dict | None = None,
               acquisition_time_ns: int | None = None) -> dict:
        """Append one record, committing immediately unless inside batch().

        A failed append closes the writer; reopen to retry.

        This prevents parser or QC history from including a rolled-back record.
        Reopening reconstructs state exclusively from committed records.
        """
        try:
            return self._append_record(stream, payload, event_time_ns=event_time_ns,
                receive_time_ns=receive_time_ns, source_timestamp=source_timestamp,
                source_sequence=source_sequence, timestamp_basis=timestamp_basis,
                timestamp_uncertainty_ns=timestamp_uncertainty_ns, provenance=provenance,
                acquisition_time_ns=acquisition_time_ns)
        except Exception:
            self.close()
            raise

    def _append_record(self, stream: str, payload: bytes | str, *, event_time_ns: int | str | None,
                       receive_time_ns: int | str | None, source_timestamp: Any,
                       source_sequence: int | None, timestamp_basis: str | None,
                       timestamp_uncertainty_ns: int | None, provenance: dict | None,
                       acquisition_time_ns: int | None) -> dict:
        if self.closed:
            raise ValueError("Writer is closed")
        if not self._batching:
            self._refresh()
        if stream not in self.parsers:
            raise KeyError(f"Unknown stream: {stream}")
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        if not isinstance(payload, bytes):
            raise ValueError("payload must be bytes or UTF-8 text")
        if provenance is not None and not isinstance(provenance, dict):
            raise ValueError("provenance must be a JSON object")
        event = parse_ns(event_time_ns) if event_time_ns is not None else None
        receive = parse_ns(receive_time_ns) if receive_time_ns is not None else None
        acquisition = ensure_ns(acquisition_time_ns) if acquisition_time_ns is not None else max(now_ns(), self.last_acquisition_ns)
        if acquisition < self.last_acquisition_ns:
            raise ValueError("Acquisition time cannot move backwards; event time may")
        config = self._streams[stream]
        basis = timestamp_basis or config.timestamp_basis
        if basis not in {"device", "GPS", "gps", "acquisition", "reception", "reconstructed", "unknown"}:
            raise ValueError("Unknown timestamp_basis")
        if timestamp_uncertainty_ns is None:
            timestamp_uncertainty_ns = config.timestamp_uncertainty_ns
        if timestamp_uncertainty_ns is not None and ensure_ns(timestamp_uncertainty_ns) < 0:
            raise ValueError("Timestamp uncertainty must be nonnegative")
        if source_sequence is not None:
            ensure_ns(source_sequence)
        parsed = self.parsers[stream].parse(payload, event_time_ns=event, source_timestamp=source_timestamp)
        path, db = self._segment(stream, acquisition)
        number = self.numbers.get(stream, 0) + 1
        diagnostics = list(parsed.diagnostics)
        samples = []
        if parsed.valid:
            instrument = self._instruments[stream]
            for channel in config.channels:
                native = parsed.fields.get(channel.input_field)
                value, revision, cal_diagnostics = apply(native, channel, instrument.device_uuid, parsed.event_time_ns)
                diagnostics.extend(f"{channel.key}: {message}" for message in cal_diagnostics)
                if self.storage_layout == 'compact':
                    # Stateless QC belongs to retrieval; acquisition stores
                    # values, calibration provenance, and parser diagnostics.
                    flag, results = 2, {}
                else:
                    flag, results = self.qc.evaluate(channel, value, parsed.event_time_ns)
                for test, result in results.items():
                    if result.get("reason") and "nonincreasing" in result["reason"].lower():
                        diagnostics.append(f"{channel.key}: {result['reason']}")
                native_type = self._native_types[stream].get(channel.input_field, channel.value_type)
                output_type = channel.value_type
                # Non-identity numeric transforms produce real-valued measurements.
                if channel.calibration and channel.calibration.method != "identity":
                    output_type = "float64_array" if channel.value_type.endswith("_array") else "float64"
                samples.append((channel.key, storage.encode_value(value, output_type), storage.encode_value(native, native_type), flag, results, revision))
        with nullcontext() if self._batching else db:
            record_values = (number, acquisition, parsed.event_time_ns, receive, json.dumps(parsed.source_timestamp, allow_nan=False),
                 source_sequence if source_sequence is not None else parsed.source_sequence, config.clock_id, basis,
                 timestamp_uncertainty_ns, payload, parsed.payload_encoding, json.dumps(provenance or {}, allow_nan=False),
                 "ok" if parsed.valid else "invalid", json.dumps(diagnostics, allow_nan=False))
            if self.storage_layout == 'compact':
                from .compact import insert_record
                record = dict(zip(('acquisition_number','acquisition_time_ns','event_time_ns','receive_time_ns',
                    'source_timestamp','source_sequence','clock_id','timestamp_basis','timestamp_uncertainty_ns',
                    'native_payload','payload_encoding','source_provenance','parsing_status','diagnostics'), record_values))
                logical_samples = []
                for key, value, native, flag, results, revision in samples:
                    logical = dict(zip(('value_type','value_integer','value_real','value_text','value_blob'), value))
                    logical.update(zip(('native_type','native_integer','native_real','native_text','native_blob'), native))
                    logical.update(channel_key=key, event_time_ns=parsed.event_time_ns,
                                   calibration_revision=revision, processing_version=storage.VERSION)
                    logical_samples.append(logical)
                record_id = insert_record(db, record, logical_samples)
            else:
                cursor = db.execute("""INSERT INTO records (acquisition_number,acquisition_time_ns,event_time_ns,receive_time_ns,
                source_timestamp,source_sequence,clock_id,timestamp_basis,timestamp_uncertainty_ns,native_payload,
                payload_encoding,source_provenance,parsing_status,diagnostics) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                record_values)
                record_id = cursor.lastrowid
                for channel_key, value, native, flag, results, revision in samples:
                    result = db.execute("""INSERT INTO samples (record_id,channel_key,event_time_ns,value_type,value_integer,value_real,value_text,value_blob,
                    native_type,native_integer,native_real,native_text,native_blob,qc,qc_evaluation_state,calibration_revision,processing_version)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (record_id, channel_key, parsed.event_time_ns, *value, *native, flag,
                    "not_evaluated" if flag == 2 else "evaluated", revision, storage.VERSION))
                    for test, evaluation in results.items():
                        db.execute("INSERT INTO qc_results VALUES (?,?,?,?)", (result.lastrowid, test, evaluation["flag"], evaluation.get("reason")))
        self.numbers[stream] = number
        self.last_acquisition_ns = acquisition
        info = self._catalog_infos[path]
        info["record_count"] += 1
        info["sample_count"] += len(samples)
        for basis, timestamp in (("event", parsed.event_time_ns), ("receive", receive)):
            if timestamp is not None:
                minimum, maximum = f"min_{basis}_time_ns", f"max_{basis}_time_ns"
                info[minimum] = min(info[minimum], timestamp) if info[minimum] is not None else timestamp
                info[maximum] = max(info[maximum], timestamp) if info[maximum] is not None else timestamp
        if self._batching:
            self._dirty.add(stream)
        else:
            storage.update_catalog(self.root, path, info=info)
        return {"segment": path.relative_to(self.root).as_posix(), "record_id": record_id,
                "acquisition_number": number, "samples": len(samples), "diagnostics": diagnostics,
                "parsed_records": int(parsed.valid), "rejected_records": int(not parsed.valid),
                "invalid_fields": sum(message.startswith("invalid_field:") for message in parsed.diagnostics),
                "missing_fields": sum(value is None for value in parsed.fields.values()) if parsed.valid else 0}

    def ingest(self, stream: str, source: str | Path, *, retain_original: bool = False,
               sidecar: str | Path | None = None, has_header: bool | None = None,
               skip_blank_lines: bool = False, batch_size: int = 1000) -> dict:
        """Import through the stream's parser, with optional CSV source framing.

        Rolling CSV sources may share a reviewed schema while only their first
        chunk has a header. Explicit overrides change framing only, preserve
        original source ordinals, and are retained in record provenance. Blank
        logical records are skipped only when requested; quoted empty fields
        and malformed headers still pass through the ordinary TAS parser.
        Outside an explicit caller-owned batch, commit bounded record chunks.
        """
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 10000:
            raise ValueError("batch_size must be an integer from 1 to 10000")
        if not self._batching:
            self._refresh()
        if stream not in self.config.streams():
            raise KeyError(f"Unknown stream: {stream}")
        config = self.config.streams()[stream].parser
        if has_header is not None and not isinstance(has_header, bool):
            raise ValueError("has_header must be a boolean or None")
        if not isinstance(skip_blank_lines, bool):
            raise ValueError("skip_blank_lines must be a boolean")
        if config.type != "csv" and (has_header is not None or skip_blank_lines):
            raise ValueError("Source header and blank-line overrides apply only to CSV")
        if has_header is False and not config.fieldnames:
            raise ValueError("Headerless CSV source overrides require configured fieldnames")
        overrides = {}
        if has_header is not None:
            overrides["has_header"] = has_header
        if skip_blank_lines:
            overrides["skip_blank_lines"] = True
        source = Path(source).resolve()
        checksum = storage.digest_file(source)
        relative = None
        if retain_original:
            # Digest prefix prevents collisions between files with the same name.
            relative = f"sources/{checksum}-{source.name}"
            destination = storage.safe_path(self.root, relative)
            if not destination.exists():
                shutil.copyfile(source, destination)
        timestamps = {}
        sidecar_provenance = None
        if sidecar is not None:
            sidecar_path = Path(sidecar)
            sidecar_digest = storage.digest_file(sidecar_path)
            sidecar_relative = None
            if retain_original:
                sidecar_relative = f"sources/{sidecar_digest}-{sidecar_path.name}"
                destination = storage.safe_path(self.root, sidecar_relative)
                if not destination.exists():
                    shutil.copyfile(sidecar_path, destination)
            sidecar_provenance = {"source_name": sidecar_path.name, "sha256": sidecar_digest, "retained_path": sidecar_relative}
            with sidecar_path.open(newline="") as file:
                for row in csv.DictReader(file):
                    ordinal = int(row["ordinal"])
                    if ordinal < 1 or ordinal in timestamps:
                        raise ValueError("Sidecar ordinals must be unique positive 1-based integers")
                    timestamps[ordinal] = parse_ns(row["event_time"])
        parser = self.parsers[stream]
        if config.type == "csv":
            # Header state belongs to each input file, not the lifetime of a
            # stream. Explicit fieldnames keep live appends/restarts identical.
            source_config = config.model_copy(update={"has_header": has_header}) if has_header is not None else config
            parser = self.parsers[stream] = make_parser(source_config)
        count = 0
        first_record = True
        with source.open("rb") as file:
            if config.type == "binary":
                iterator = iter(lambda: file.read(config.record_length), b"")
            elif config.type == "csv":
                iterator = iter_csv_records(file, config.delimiter)
            else:
                iterator = iter(file.readline, b"")
            numbered = enumerate(iterator, start=1)
            while chunk := list(itertools.islice(numbered, batch_size)):
                with nullcontext() if self._batching else self.batch():
                    for ordinal, payload in chunk:
                        if skip_blank_lines and not payload.strip():
                            continue
                        if first_record:
                            first_record = False
                            if config.type == "csv" and parser.config.has_header and parser.is_header(payload):
                                continue
                        provenance = {"source_name": source.name, "sha256": checksum, "ordinal": ordinal, "retained_path": relative}
                        if overrides:
                            provenance["parser_overrides"] = overrides
                        if sidecar_provenance:
                            provenance["timestamp_sidecar"] = sidecar_provenance
                        self.append(stream, payload, event_time_ns=timestamps.get(ordinal), timestamp_basis="reconstructed" if ordinal in timestamps else None, provenance=provenance)
                        count += 1
        result = {"records": count, "sha256": checksum, "retained_path": relative}
        if overrides:
            result["parser_overrides"] = overrides
        return result

    def append_envelope(self, envelope: dict) -> dict:
        if not isinstance(envelope, dict):
            raise ValueError("A record envelope must be a JSON object")
        envelope = dict(envelope)
        stream = envelope.pop("stream")
        if ("payload" in envelope) == ("payload_base64" in envelope):
            raise ValueError("Provide exactly one of payload and payload_base64")
        encoded = envelope.pop("payload_base64", None)
        payload = base64.b64decode(encoded, validate=True) if encoded is not None else envelope.pop("payload")
        return self.append(stream, payload, **envelope)

    def _seal_path(self, path: Path, db: sqlite3.Connection | None = None) -> None:
        if path.suffix == '.parquet':
            # A sealed Parquet file is immutable. Recovery can restore its
            # missing checksum/catalog without opening it as writable SQLite.
            digest = storage.digest_file(path)
            Path(str(path) + '.sha256').write_text(digest + '\n')
            storage.update_catalog(self.root, path)
            return
        if db is None:
            db = self._writer_db(path)
        with db:
            db.execute("UPDATE segment_meta SET sealed=1")
        checkpoint = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint[0] != 0:
            with db:
                db.execute("UPDATE segment_meta SET sealed=0")
            raise ValueError("A reader prevented WAL checkpoint; retry seal after closing readers")
        try:
            db.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.OperationalError:
            with db:
                db.execute("UPDATE segment_meta SET sealed=0")
            raise
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        db.close()
        if integrity != "ok":
            raise ValueError(f"Segment integrity failed: {path.name}: {integrity}")
        digest = storage.digest_file(path)
        storage.safe_path(self.root, path.relative_to(self.root).as_posix() + ".sha256").write_text(digest + "\n")
        info = self._catalog_infos.get(path)
        if info is not None:
            info.update(sealed=1, checksum=digest)
        storage.update_catalog(self.root, path, info=info)

    def _seal_active(self, key: str) -> None:
        path, db, _ = self.active[key]
        # Sealing is also a transaction boundary during a batch.
        db.commit()
        self._seal_path(path, db)
        del self.active[key]
        self._catalog_infos.pop(path, None)
        self._dirty.discard(key)

    def seal(self) -> None:
        for key in list(self.active):
            self._seal_active(key)

    def close(self) -> None:
        if self.closed:
            return
        for _, db, _ in self.active.values():
            # SQLite close discards pending transactions, including cancelled
            # batches, and is safe if finalization already closed a connection.
            db.close()
        self.active.clear()
        self._catalog_infos.clear()
        self._dirty.clear()
        self.lock.close()
        self.closed = True

    def __enter__(self) -> "ArchiveWriter":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
