"""Measure two compact SQLite layouts on one segment from every publisher.

This is a storage experiment, not a TAS reader/writer or migration. The archive
is opened read-only. Scratch databases are deleted on exit. Run from repo root.
Both layouts retain exact native payloads and record fields. Only identical
native/materialized values and constant metadata are shared. QC flags remain
individual SQL integers. Original retained files are added to projections.
"""
from __future__ import annotations

import itertools
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile


ROOT = Path(__file__).resolve().parent


def measure(path: Path, scratch: Path) -> dict:
    src = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    src.row_factory = sqlite3.Row
    channels = [row[0] for row in src.execute(
        'SELECT DISTINCT channel_key FROM samples ORDER BY channel_key')]
    tests = [row[0] for row in src.execute(
        'SELECT DISTINCT test_identifier FROM qc_results ORDER BY test_identifier')]
    assert tests == ['missing', 'scientific_review']
    channel_ids = {key: i for i, key in enumerate(channels)}
    meta = {}
    constants = src.execute('''SELECT DISTINCT clock_id,timestamp_basis,
        payload_encoding,parsing_status,diagnostics FROM records''').fetchall()
    assert len(constants) == 1
    meta['record_constants'] = dict(constants[0])
    meta['segment'] = dict(src.execute('SELECT * FROM segment_meta').fetchone())
    meta['qc_reasons'] = [tuple(row) for row in src.execute(
        'SELECT DISTINCT test_identifier,reason FROM qc_results')]
    assert len(meta['qc_reasons']) == len(tests)
    meta['channels'] = []
    for key in channels:
        definitions = src.execute('''SELECT DISTINCT channel_key,value_type,
            native_type,qc,qc_evaluation_state,calibration_revision,processing_version
            FROM samples WHERE channel_key=?''', (key,)).fetchall()
        assert len(definitions) == 1
        meta['channels'].append(dict(definitions[0]))
    common = '''record_id INTEGER PRIMARY KEY, acquisition_number INTEGER,
        acquisition_time_ns INTEGER,event_time_ns INTEGER,receive_time_ns INTEGER,
        source_timestamp TEXT,source_sequence INTEGER,timestamp_uncertainty_ns INTEGER,
        native_payload BLOB,source_id INTEGER,ordinal INTEGER'''
    connections = {}
    for layout in ('narrow', 'wide'):
        db = sqlite3.connect(scratch / f'{layout}.sqlite')
        db.execute('CREATE TABLE metadata (definition TEXT)')
        db.execute('INSERT INTO metadata VALUES (?)', (json.dumps(meta),))
        db.execute('CREATE TABLE sources (source_id INTEGER PRIMARY KEY, definition TEXT)')
        extra = '' if layout == 'narrow' else ''.join(
            f',c{i},c{i}_missing INTEGER,c{i}_review INTEGER' for i in range(len(channels)))
        db.execute(f'CREATE TABLE records ({common}{extra})')
        if layout == 'narrow':
            db.execute('''CREATE TABLE samples (record_id INTEGER,channel_id INTEGER,
                value,missing INTEGER,review INTEGER,
                PRIMARY KEY(record_id,channel_id)) WITHOUT ROWID''')
        connections[layout] = db
    sources = {}
    samples = src.execute('''SELECT s.*,m.flag AS missing_flag,r.flag AS review_flag
        FROM samples s JOIN qc_results m ON m.sample_id=s.sample_id AND m.test_identifier='missing'
        JOIN qc_results r ON r.sample_id=s.sample_id AND r.test_identifier='scientific_review'
        ORDER BY s.record_id,s.channel_key''')
    groups = itertools.groupby(samples, lambda s: s['record_id'])
    count = 0
    provenance_bytes = 0
    record_hash = hashlib.sha256()
    sample_hash = hashlib.sha256()
    for record, (sample_record_id, group) in zip(
            src.execute('SELECT * FROM records ORDER BY record_id'), groups, strict=True):
        assert record['record_id'] == sample_record_id
        provenance_bytes += len(record['source_provenance'].encode())
        provenance = json.loads(record['source_provenance'])
        ordinal = provenance.pop('ordinal')
        definition = json.dumps(provenance, sort_keys=True)
        if definition not in sources:
            sources[definition] = len(sources) + 1
            for db in connections.values():
                db.execute('INSERT INTO sources VALUES (?,?)', (sources[definition], definition))
        base = tuple(record[key] for key in (
            'record_id', 'acquisition_number', 'acquisition_time_ns', 'event_time_ns',
            'receive_time_ns', 'source_timestamp', 'source_sequence',
            'timestamp_uncertainty_ns', 'native_payload')) + (sources[definition], ordinal)
        record_hash.update(repr(base).encode())
        wide = []
        narrow = []
        for expected_key, sample in zip(channels, group, strict=True):
            assert sample['channel_key'] == expected_key
            assert sample['event_time_ns'] == record['event_time_ns']
            assert sample['value_type'] == sample['native_type']
            for suffix in ('integer', 'real', 'text', 'blob'):
                assert sample[f'value_{suffix}'] == sample[f'native_{suffix}']
            values = [sample[f'value_{suffix}'] for suffix in ('integer', 'real', 'text', 'blob')]
            value = next((value for value in values if value is not None), None)
            flags = (sample['missing_flag'], sample['review_flag'])
            wide.extend((value, *flags))
            narrow.append((sample_record_id, channel_ids[expected_key], value, *flags))
        for row in narrow:
            sample_hash.update(repr(row).encode())
        for layout, values in [('narrow', base), ('wide', (*base, *wide))]:
            connections[layout].execute(
                f'INSERT INTO records VALUES ({",".join("?" for _ in values)})', values)
        connections['narrow'].executemany('INSERT INTO samples VALUES (?,?,?,?,?)', narrow)
        count += 1
    result = {'representative_records': count, 'channels': len(channels),
              'provenance_bytes_per_record': provenance_bytes / count}
    for layout, db in connections.items():
        db.execute('CREATE INDEX records_event_time ON records(event_time_ns)')
        db.execute('CREATE UNIQUE INDEX records_acquisition ON records(acquisition_number)')
        if layout == 'narrow':
            db.execute('CREATE INDEX samples_channel_record ON samples(channel_id,record_id)')
        db.commit()
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        actual_records = hashlib.sha256()
        for row in db.execute('SELECT * FROM records ORDER BY record_id'):
            actual_records.update(repr(row[:11]).encode())
        assert actual_records.digest() == record_hash.digest()
        actual_samples = hashlib.sha256()
        if layout == 'narrow':
            for row in db.execute('SELECT * FROM samples ORDER BY record_id,channel_id'):
                actual_samples.update(repr(row).encode())
        else:
            for row in db.execute('SELECT * FROM records ORDER BY record_id'):
                for channel_id in range(len(channels)):
                    offset = 11 + 3 * channel_id
                    value_flags = row[offset:offset + 3]
                    actual_samples.update(repr((row[0], channel_id, *value_flags)).encode())
        assert actual_samples.digest() == sample_hash.digest()
        assert json.loads(db.execute('SELECT definition FROM metadata').fetchone()[0]) == json.loads(json.dumps(meta))
        assert dict(db.execute('SELECT definition,source_id FROM sources')) == sources
        db.close()
        result[layout + '_bytes'] = (scratch / f'{layout}.sqlite').stat().st_size
    result['round_trip'] = 'Exact record fields/raw payloads, values and per-test flags verified in both layouts'
    src.close()
    return result


def main() -> None:
    audit = json.loads((ROOT / 'storage_analysis.json').read_text())
    result = {'scope': 'One largest segment per stream; weighted projection, not a full rebuild',
              'streams': {}}
    totals = {'narrow': 0, 'wide': 0}
    with tempfile.TemporaryDirectory(prefix='tas-storage-probe-') as temp:
        for i, (key, stream) in enumerate(audit['streams'].items()):
            scratch = Path(temp) / str(i)
            scratch.mkdir()
            row = measure(Path(stream['representative']), scratch)
            row['source_segment'] = stream['representative']
            for layout in totals:
                size = row[layout + '_bytes'] / row['representative_records'] * stream['records']
                row[layout + '_projected_stream_bytes'] = round(size)
                totals[layout] += size
            result['streams'][key] = row
            print(key, row['narrow_bytes'], row['wide_bytes'], flush=True)
    scale = json.loads((ROOT / 'scale_checks.json').read_text())
    # Preserve all non-segment bytes, including original files and catalog/config.
    other = audit['archive_bytes'] - sum(audit['objects_bytes'].values())
    result['unchanged_nonsegment_bytes'] = other
    result['source_bytes'] = scale['source_bytes']
    result['projections'] = {
        key: {'total_bytes': round(size + other),
              'source_multiple': round((size + other) / scale['source_bytes'], 3)}
        for key, size in totals.items()}
    (ROOT / 'storage_probe.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result['projections'], indent=2))


if __name__ == '__main__':
    main()
