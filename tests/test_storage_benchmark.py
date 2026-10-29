"""Benchmark evidence must preserve identical populations and safe output paths."""
import hashlib
import sqlite3
from pathlib import Path

import pytest

from icyseas_telemetry.storage_benchmark import _fingerprint, _pages, _slice_segment, benchmark_storage


def test_slice_preserves_duplicate_boundaries_payloads_and_source(tmp_path):
    source, destination = tmp_path / 'original.sqlite', tmp_path / 'subset.sqlite'
    with sqlite3.connect(source) as db:
        db.executescript('''
            CREATE TABLE segment_meta(segment_uuid TEXT PRIMARY KEY);
            CREATE TABLE records(record_id INTEGER PRIMARY KEY,event_time_ns INTEGER,native_payload BLOB);
            CREATE TABLE samples(sample_id INTEGER PRIMARY KEY,record_id INTEGER,value_real REAL);
            CREATE TABLE qc_results(sample_id INTEGER,test_identifier TEXT,flag INTEGER);
            CREATE INDEX records_event_time ON records(event_time_ns);
            INSERT INTO segment_meta VALUES ('frozen-identity');
        ''')
        for number, timestamp in enumerate([0, 1, 1, 2], 1):
            db.execute('INSERT INTO records VALUES (?,?,?)', (number, timestamp, bytes([0, number, 255])))
            db.execute('INSERT INTO samples VALUES (?,?,?)', (number, number, number * 1.25))
            db.execute('INSERT INTO qc_results VALUES (?,?,?)', (number, 'missing', 1))
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    assert _slice_segment(source, destination, 1, 2) == 2
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    with sqlite3.connect(destination) as db:
        assert db.execute('SELECT * FROM records ORDER BY record_id').fetchall() == [(2, 1, b'\x00\x02\xff'), (3, 1, b'\x00\x03\xff')]
        assert db.execute('SELECT count(*) FROM samples').fetchone()[0] == 2
        assert db.execute('SELECT count(*) FROM qc_results').fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE name='records_event_time'").fetchone()[0] == 1


def test_fingerprints_detect_binary_value_and_record_multiplicity():
    record = {'record_id': 1, 'native_payload': b'\x00\xff', 'value': 1.2345678901234567}
    original = _fingerprint([record])
    assert original != _fingerprint([{**record, 'native_payload': b'\x00\xfe'}])
    assert original != _fingerprint([{**record, 'value': 1.234567890123456}])
    assert original != _fingerprint([record, record])


def test_pagination_does_not_stop_at_public_page_limit():
    population = list(range(25001))
    assert list(_pages(lambda limit, offset: population[offset:offset + limit])) == population


def test_output_guards_preserve_existing_content(tmp_path):
    baseline, output = tmp_path / 'baseline', tmp_path / 'output'
    baseline.mkdir()
    output.mkdir()
    marker = output / 'unrelated.txt'
    marker.write_text('preserve')
    with pytest.raises(FileExistsError):
        benchmark_storage(baseline, output)
    with pytest.raises(ValueError, match='population.json'):
        benchmark_storage(baseline, output, resume=True)
    with pytest.raises(ValueError, match='outside'):
        benchmark_storage(baseline, baseline / 'benchmark')
    assert marker.read_text() == 'preserve'


def test_all_variants_preserve_calibrated_missing_qc_and_query_results(tmp_path):
    pytest.importorskip('pyarrow')
    pytest.importorskip('zstandard')
    pytest.importorskip('psutil')
    import json
    from uuid import uuid4
    from icyseas_telemetry import Archive, storage
    from icyseas_telemetry.calibration import apply
    from icyseas_telemetry.qc import evaluate_sample
    from icyseas_telemetry.timeutil import format_ns, parse_ns

    example = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    archive = Archive.create(tmp_path / 'legacy', example)
    config = archive.config
    stream = config.streams()['ctd.01.csv']
    instrument = config.instrument_for_stream(stream.key)
    channel = config.channels()['ctd.01.temperature']
    digest = next((archive.root / 'revisions').glob('*.toml')).stem
    path = archive.root / 'streams' / stream.key / 'fixture.sqlite'
    path.parent.mkdir()
    base = parse_ns('2026-01-02T00:00:00Z')
    with sqlite3.connect(path) as db:
        # A deliberately frozen v0.1 fixture, independent of the current writer default.
        db.executescript(storage.SCHEMA)
        db.execute('INSERT INTO segment_meta VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (str(uuid4()), stream.key, str(stream.uuid), instrument.key,
                    str(instrument.device_uuid), str(instrument.installation_uuid), digest,
                    base, base, 1, '0.1.0'))
        # Sparse, duplicate, and acquisition-out-of-order observations all survive.
        for record_id, (offset, native) in enumerate([(0, 2000), (2, None), (1, 2200), (1, 2300), (3, 9000)], 1):
            event = base + offset * 1_000_000_000
            value, revision, diagnostics = apply(native, channel, instrument.device_uuid, event)
            payload = f'{format_ns(event)},{native},34.5,12.25\n'.encode()
            fields = dict(record_id=record_id, acquisition_number=record_id, acquisition_time_ns=base + record_id,
                          event_time_ns=event, receive_time_ns=event, source_timestamp='null', source_sequence=None,
                          clock_id='fixture-clock', timestamp_basis='device', timestamp_uncertainty_ns=None,
                          native_payload=payload, payload_encoding='utf-8', source_provenance=json.dumps({'ordinal': record_id}),
                          parsing_status='ok', diagnostics=json.dumps(diagnostics))
            db.execute(f"INSERT INTO records ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})", list(fields.values()))
            sample = dict(sample_id=record_id, record_id=record_id, channel_key=channel.key, event_time_ns=event)
            sample.update(dict(zip(('value_type', 'value_integer', 'value_real', 'value_text', 'value_blob'), storage.encode_value(value, 'float64'))))
            sample.update(dict(zip(('native_type', 'native_integer', 'native_real', 'native_text', 'native_blob'), storage.encode_value(native, 'int32'))))
            flag, results = evaluate_sample(channel, value)
            sample.update(qc=flag, qc_evaluation_state='evaluated', calibration_revision=revision, processing_version='0.1.0')
            db.execute(f"INSERT INTO samples ({','.join(sample)}) VALUES ({','.join('?' for _ in sample)})", list(sample.values()))
            db.executemany('INSERT INTO qc_results VALUES (?,?,?,?)', [(record_id, name, result['flag'], result['reason']) for name, result in results.items()])
    storage.rebuild_index(archive.root)
    assert archive.observations(channel.key)[0]['value'] == 15.0
    result = benchmark_storage(archive.root, tmp_path / 'benchmark', duration_seconds=4,
                               row_group_seconds=(1,), compression_levels=(3,), repeats=1)
    assert result['selected_records'] == 5
    assert result['all_equivalent']
    assert len(result['variants']) == 4
    from icyseas_telemetry.query import QueryService
    assert archive.at(base + 500_000_000, [channel.key])[0]['value'] == 16.5
    for name, variant in result['variants'].items():
        assert variant['equivalent_to_A']
        assert variant['query_equivalent_to_A']
        if variant['mode'] != 'C':
            service = QueryService(tmp_path / 'benchmark' / name)
            assert service.at(base + 500_000_000, [channel.key]) == archive.at(base + 500_000_000, [channel.key])
            observations = service.observations(channel.key)
            assert {item['qc'] for item in observations} == {1, 4, 9}
            assert observations[0]['native_value'] == 2000 and observations[0]['value'] == 15.0
        assert set(variant['access']['operations']) == {'latest', 'window_1s', 'window_60s', 'window_1800s', 'synchronized', 'sequential_stream'}


def test_streaming_benchmark_replays_raw_payloads_through_both_writers(tmp_path):
    pytest.importorskip('psutil')
    from icyseas_telemetry import Archive
    from icyseas_telemetry.dpi_registry import build_configuration
    from icyseas_telemetry.storage_benchmark import benchmark_streaming_ingestion

    configuration = tmp_path / 'instruments.toml'
    configuration.write_text(build_configuration(labview_utc_offset_seconds=0,
                                                 publisher_directories=['CTD 1 Publisher']))
    source = Archive.create(tmp_path / 'source', configuration, storage_layout='legacy')
    with source.writer() as writer:
        with writer.batch():
            for seconds in range(3):
                writer.append('ctd.01.samples', f'{3741300434 + seconds}.105721,12.5,4,3,2,34,1500\r\n'.encode())
        writer.seal()
    result = benchmark_streaming_ingestion(source.root, tmp_path / 'streaming')
    assert result['all_verified']
    for variant in result['variants'].values():
        assert variant['records'] == 3
        assert variant['equivalent_population_and_scientific_probes']
        assert variant['streaming_ingestion']['wall_seconds'] > 0
        assert variant['sealing']['wall_seconds'] > 0
        assert variant['records_per_second'] > 0
