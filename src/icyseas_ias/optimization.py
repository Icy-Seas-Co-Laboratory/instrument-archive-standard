"""Verified archive snapshots. Existing archives are never edited or removed."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time

from . import defaults, storage


class SourceReferences:
    """Locate original record bytes without decoding or rewriting their content.

    Ordinals are physical start lines for the DPI CSV sources. For generic
    archives, only references already carrying verified offsets are reused.
    Unreferenced records stay inline. Cached source handles are bounded.
    """
    def __init__(self, root: Path, *, physical_line_ordinals: bool = False):
        self.root = root
        self.physical_line_ordinals = physical_line_ordinals
        self.files = OrderedDict()
        self.referenced_bytes = 0
        self.referenced_records = 0

    def locate(self, record: dict, parser_config=None) -> tuple[int, int] | None:
        provenance = json.loads(record['source_provenance'])
        retained = provenance.get('retained_path')
        if not retained:
            return None
        ordinal = provenance.get('ordinal')
        existing_offset = record.get('source_byte_offset')
        if existing_offset is None and (not isinstance(ordinal, int) or ordinal < 1):
            return None
        if retained not in self.files:
            path = storage.safe_path(self.root, retained)
            if not path.is_file():
                raise ValueError(f'Missing retained original: {retained}')
            if len(self.files) >= 8:
                _, (file, _, _) = self.files.popitem(last=False)
                file.close()
            self.files[retained] = (path.open('rb'), 1, None)
        file, line, iterator = self.files.pop(retained)
        if existing_offset is not None:
            file.seek(existing_offset)
        else:
            if ordinal < line:
                file.seek(0)
                line = 1
                iterator = None
            if not self.physical_line_ordinals:
                if parser_config is None:
                    file.close()
                    raise ValueError('A frozen parser is required to resolve logical source ordinals')
                if iterator is None:
                    if parser_config.type == 'csv':
                        from .parsers import iter_csv_records
                        iterator = iter_csv_records(file, parser_config.delimiter)
                    elif parser_config.type == 'binary':
                        iterator = iter(lambda: file.read(parser_config.record_length), b'')
                    else:
                        iterator = iter(file.readline, b'')
                while line < ordinal:
                    if next(iterator, None) is None:
                        raise ValueError(f'Source ordinal exceeds retained original: {retained}:{ordinal}')
                    line += 1
            else:
                while line < ordinal:
                    if not file.readline():
                        raise ValueError(f'Source ordinal exceeds retained original: {retained}:{ordinal}')
                    line += 1
        offset = file.tell()
        payload = record['native_payload']
        actual = next(iterator, None) if not self.physical_line_ordinals and existing_offset is None else file.read(len(payload))
        if actual != payload:
            file.close()
            raise ValueError(f'Native payload differs from retained byte slice: {retained}:{ordinal}')
        line = (ordinal or line) + (max(1, payload.count(b'\n')) if self.physical_line_ordinals else 1)
        self.files[retained] = (file, line, iterator)
        self.referenced_bytes += len(payload)
        self.referenced_records += 1
        return offset, len(payload)

    def close(self):
        for file, _, _ in self.files.values():
            file.close()
        self.files.clear()


def materialize_inline(path: Path, source_root: Path) -> None:
    """Keep native record bytes once, without dangling original-file pointers.

    This record-retention mode does not preserve skipped source-file headers,
    blank lines or ancillary files. Complete original-file retention uses the
    source-reference mode instead.
    """
    from .compact import decode_record
    def unlink_originals(value):
        if isinstance(value, dict):
            return {key: None if key == 'retained_path' else unlink_originals(item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [unlink_originals(item) for item in value]
        return value
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute('SELECT * FROM records WHERE native_payload IS NULL ORDER BY record_id'):
            record = storage.resolve_native_payload(source_root, decode_record(db, row))
            db.execute('UPDATE records SET native_payload=?,source_byte_offset=NULL,source_byte_length=NULL WHERE record_id=?',
                       (record['native_payload'], record['record_id']))
        # Source dictionaries are bounded. Normalizing a storage pointer does
        # not alter native payload bytes or source identity/hash/ordinal.
        rows = db.execute("SELECT dictionary_id,payload FROM compact_dictionary WHERE kind='source'").fetchall()
        for row in rows:
            payload = json.dumps(unlink_originals(json.loads(row['payload'])), separators=(',', ':'), allow_nan=False)
            other = db.execute("SELECT dictionary_id FROM compact_dictionary WHERE kind='source' AND payload=?", (payload,)).fetchone()
            if other is not None and other[0] != row['dictionary_id']:
                db.execute('UPDATE records SET source_profile=? WHERE source_profile=?', (other[0], row['dictionary_id']))
                db.execute('DELETE FROM compact_dictionary WHERE dictionary_id=?', (row['dictionary_id'],))
            else:
                db.execute('UPDATE compact_dictionary SET payload=? WHERE dictionary_id=?', (payload, row['dictionary_id']))
        for row in db.execute('SELECT record_id,source_details FROM records WHERE source_details IS NOT NULL'):
            details = json.dumps(unlink_originals(json.loads(row['source_details'])), separators=(',', ':'), allow_nan=False)
            db.execute('UPDATE records SET source_details=? WHERE record_id=?', (details, row['record_id']))
        db.commit()


def reference_payloads(path: Path, root: Path, *, physical_line_ordinals: bool = False,
                       references: SourceReferences | None = None) -> dict:
    """Replace duplicate inline payloads only after exact byte verification."""
    from .compact import decode_record
    own = references is None
    references = references or SourceReferences(root, physical_line_ordinals=physical_line_ordinals)
    before = references.referenced_records, references.referenced_bytes
    try:
        with closing(sqlite3.connect(path)) as db:
            db.row_factory = sqlite3.Row
            meta = dict(db.execute('SELECT * FROM segment_meta').fetchone())
            parser = storage.load_revision(root, meta['config_digest']).streams()[meta['stream_key']].parser
            for physical in db.execute('SELECT * FROM records ORDER BY record_id'):
                record = decode_record(db, physical)
                # Resolve any existing reference before proving its slice.
                original = dict(record)
                byte_reference = {key: record[key] for key in ('source_byte_offset', 'source_byte_length') if key in record}
                storage.resolve_native_payload(root, original)
                original.update(byte_reference)
                found = references.locate(original, parser)
                if found is not None:
                    db.execute('UPDATE records SET native_payload=NULL,source_byte_offset=?,source_byte_length=? WHERE record_id=?',
                               (*found, record['record_id']))
            db.commit()
            # Removing inline payloads leaves free pages; reclaim them before
            # comparing SQLite size or exporting compressed sealed data.
            db.execute('VACUUM')
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Compact source-reference SQLite failed integrity check')
    finally:
        if own:
            references.close()
    return {'referenced_records': references.referenced_records - before[0],
            'duplicate_payload_bytes_removed': references.referenced_bytes - before[1]}


def optimize_archive(source: str | Path, destination: str | Path, *, segment_format: str = 'parquet',
                     retention: str = 'source-reference', source_root: str | Path | None = None,
                     physical_line_ordinals: bool = False, row_group_size: int | None = None,
                     row_group_seconds: float | None = None,
                     compression_level: int = defaults.COMPRESSION_LEVEL, metrics_path: str | Path | None = None) -> dict:
    """Build and atomically publish a self-contained, verified compact snapshot.

    The destination must be new and outside the source. The input must be
    sealed. Each Parquet file is verified cell by cell before its scratch SQLite
    copy is removed. Failure leaves an explicitly named .pending directory for
    inspection; the original archive is always intact.
    """
    from .compact import is_compact, migrate_segment, create_schema, insert_record
    from .columnar import seal_parquet, row_group_policy
    policy = row_group_policy(row_group_seconds=row_group_seconds, row_group_size=row_group_size)
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError('Snapshot must be separate from its source archive')
    if segment_format not in ('sqlite', 'parquet') or retention not in ('inline', 'source-reference'):
        raise ValueError('Unsupported segment format or retention mode')
    if retention == 'inline' and source_root is not None:
        raise ValueError('Inline mode retains records only; source-reference retains complete original files')
    pending = destination.with_name(destination.name + '.pending')
    if destination.exists() or pending.exists():
        raise ValueError('Snapshot destination or incomplete snapshot already exists')
    source_paths = storage.segment_paths(source)
    infos = [storage.segment_info(source, path) for path in source_paths]
    if any(not info['sealed'] for info in infos):
        raise ValueError('Seal the input archive before creating an archival snapshot')
    pending.mkdir(parents=True)
    began = time.perf_counter()
    for name in ('instruments.toml',):
        shutil.copyfile(source / name, pending / name)
    shutil.copytree(source / 'revisions', pending / 'revisions')
    if (source / 'analysis').exists() or (source / 'analysis').is_symlink():
        # Portable retrieval profiles are metadata beside immutable science.
        # Copy their revisions too; never follow a profile's filesystem links.
        from .ingestion import WriterLock
        with closing(WriterLock(source)):
            for path in [source / 'analysis', *sorted((source / 'analysis').rglob('*'))]:
                if path.is_symlink() or not (path.is_dir() or path.is_file()):
                    raise ValueError('Analysis metadata contains an unsupported file or symbolic link')
                target = pending / path.relative_to(source)
                if path.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    shutil.copyfile(path, target)
    (pending / 'sources').mkdir()
    manifest = []
    if retention == 'source-reference':
        for path in sorted((source / 'sources').rglob('*')):
            if path.is_file():
                relative = path.relative_to(source)
                target = pending / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                digest = storage.digest_file(path)
                if storage.digest_file(target) != digest:
                    raise ValueError('Retained original copy checksum mismatch')
        if source_root is not None:
            source_root = Path(source_root).resolve()
            for path in sorted(source_root.rglob('*')):
                if not path.is_file():
                    continue
                digest = storage.digest_file(path)
                retained = f'sources/{digest}-{path.name}'
                target = storage.safe_path(pending, retained)
                if not target.exists():
                    shutil.copyfile(path, target)
                if storage.digest_file(target) != digest:
                    raise ValueError(f'Source changed during snapshot: {path}')
                manifest.append({'original_relative_path': path.relative_to(source_root).as_posix(),
                                 'retained_path': retained, 'bytes': path.stat().st_size, 'sha256': digest})
        elif (source / 'sources_manifest.json').exists():
            manifest = json.loads((source / 'sources_manifest.json').read_text())['files']
        else:
            names = {}
            for path in source_paths:
                with storage.segment_connection(path) as db:
                    if is_compact(db):
                        objects = (json.loads(row[0]) for row in db.execute("SELECT payload FROM compact_dictionary WHERE kind='source'"))
                        for provenance in objects:
                            if provenance.get('retained_path'):
                                names[provenance['retained_path']] = provenance.get('source_relative_path') or provenance.get('source_name')
                    else:
                        for retained, original in db.execute("""SELECT DISTINCT json_extract(source_provenance,'$.retained_path'),
                            COALESCE(json_extract(source_provenance,'$.source_relative_path'),json_extract(source_provenance,'$.source_name')) FROM records"""):
                            if retained:
                                names[retained] = original
            used = set()
            for target in sorted((pending / 'sources').rglob('*')):
                if not target.is_file():
                    continue
                retained = target.relative_to(pending).as_posix()
                original = names.get(retained)
                known = bool(original) and original not in used
                original = original if known else 'unresolved/' + target.name
                used.add(original)
                manifest.append({'original_relative_path': original, 'original_path_known': known,
                                 'retained_path': retained, 'bytes': target.stat().st_size,
                                 'sha256': storage.digest_file(target)})
    (pending / 'sources_manifest.json').write_text(json.dumps({'files': manifest}, indent=2) + '\n')
    (pending / 'format.json').write_text(json.dumps({'version': '0.2.0', 'live_layout': 'compact',
        'sealed_format': segment_format, 'retention': retention, 'qc': 'sample-local-on-read-v1'}) + '\n')
    result = {'source': str(source), 'destination': str(destination), 'segment_format': segment_format,
              'retention': retention, 'segments': [], 'source_files': len(manifest),
              'row_group_policy': policy if segment_format == 'parquet' else None,
              'compression_level': compression_level if segment_format == 'parquet' else None}
    references = SourceReferences(pending, physical_line_ordinals=physical_line_ordinals)
    try:
        for path, info in zip(source_paths, infos, strict=True):
            if storage.digest_file(path) != info['checksum']:
                raise ValueError(f'Source sealed checksum mismatch: {info["path"]}')
            segment_began = time.perf_counter()
            relative = path.relative_to(source).with_suffix('.sqlite')
            target = pending / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            config = storage.load_revision(source, info['config_digest'])
            if path.suffix == '.sqlite':
                with storage.connect_read(path) as db:
                    compact_input = is_compact(db)
                if not compact_input:
                    migrate_segment(path, target, config)
                else:
                    shutil.copyfile(path, target)
            else:
                # Reuse generic logical adapters for re-exporting a mixed
                # archive, avoiding another physical format-specific pipeline.
                with closing(sqlite3.connect(target)) as db:
                    db.row_factory = sqlite3.Row
                    create_schema(db, config, info['stream_key'])
                    with storage.segment_connection(path) as meta_db:
                        meta = dict(meta_db.execute('SELECT * FROM segment_meta').fetchone())
                    db.execute('INSERT INTO segment_meta VALUES (' + ','.join('?' for _ in meta) + ')', list(meta.values()))
                    import itertools
                    groups = itertools.groupby(storage.iter_segment_samples(source, path), lambda row: row['record_id'])
                    sample_record, group = next(groups, (None, ()))
                    for record in storage.iter_segment_records(source, path):
                        samples = list(group) if sample_record == record['record_id'] else []
                        if samples:
                            sample_record, group = next(groups, (None, ()))
                        insert_record(db, record, samples)
                    db.commit()
            row = {'input': info['path'], 'compact_inline_bytes': target.stat().st_size}
            if retention == 'source-reference':
                row.update(reference_payloads(target, pending, references=references))
            else:
                materialize_inline(target, source)
            row['compact_retained_bytes'] = target.stat().st_size
            if segment_format == 'parquet':
                sealed = target.with_suffix('.parquet')
                row['seal'] = seal_parquet(target, sealed, row_group_size=row_group_size,
                    row_group_seconds=row_group_seconds, compression_level=compression_level)
                # Verified output and checksum exist. This is a new snapshot;
                # input archive still contains the independent original segment.
                target.unlink()
                target = sealed
            else:
                Path(str(target) + '.sha256').write_text(storage.digest_file(target) + '\n')
            row.update(output=target.relative_to(pending).as_posix(), seconds=time.perf_counter() - segment_began,
                       final_bytes=target.stat().st_size)
            result['segments'].append(row)
            if metrics_path:
                Path(metrics_path).write_text(json.dumps(result, indent=2) + '\n')
            print(f'Compacted {len(result["segments"])}/{len(source_paths)}: {info["stream_key"]}', file=sys.stderr, flush=True)
    finally:
        references.close()
    storage.rebuild_index(pending)
    from .validation import validate_archive
    result['validation'] = validate_archive(pending)
    if not result['validation']['valid']:
        raise ValueError('Snapshot validation failed: ' + '; '.join(result['validation']['errors'][:5]))
    # Full logical equivalence is independently checked by the audit; source
    # archives remain available even after the new snapshot is published.
    result.update(seconds=time.perf_counter() - began,
                  total_bytes=sum(p.stat().st_size for p in pending.rglob('*') if p.is_file()))
    os.replace(pending, destination)
    if metrics_path:
        Path(metrics_path).write_text(json.dumps(result, indent=2) + '\n')
    return result
