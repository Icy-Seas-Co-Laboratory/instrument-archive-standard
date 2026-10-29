"""Metadata reads exact structural counts without decoding scientific values."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import sqlite3
from threading import Lock
import time

import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry import explorer_queries as explorer
from test_explorer_queries import build, BASE, CHANNEL, STREAM


def expected_coverage(archive, channel):
    rows = archive.observations(channel, limit=10_000)
    times = [row['event_time_ns'] for row in rows if row['event_time_ns'] is not None]
    return {'start_ns': str(min(times)) if times else None,
            'end_ns': str(max(times) + 1) if times else None,
            'count': len(times), 'untimed_count': len(rows) - len(times)}


def make_sparse(archive, layout):
    path = storage.segment_paths(archive.root)[0]
    with sqlite3.connect(path) as db:
        if layout == 'legacy':
            db.execute('DELETE FROM samples WHERE channel_key=? AND record_id=2', (CHANNEL,))
            db.execute('UPDATE samples SET event_time_ns=NULL WHERE channel_key=? AND record_id=1', (CHANNEL,))
            db.execute('UPDATE samples SET event_time_ns=? WHERE channel_key=? AND record_id=3',
                       (BASE - 2_000_000_000, CHANNEL))
            db.execute('UPDATE samples SET value_real=NULL WHERE channel_key=? AND record_id=4', (CHANNEL,))
        else:
            profile = db.execute('SELECT payload FROM compact_dictionary WHERE dictionary_id='
                                 '(SELECT c0_profile FROM records WHERE record_id=1)').fetchone()[0]
            metadata = json.loads(profile)
            metadata['event_time_ns'] = None
            db.execute('UPDATE records SET c0_profile=NULL,c0_details=? WHERE record_id=1', (json.dumps(metadata),))
            metadata['event_time_ns'] = BASE - 2_000_000_000
            identity = db.execute("INSERT INTO compact_dictionary(kind,payload) VALUES ('sample',?)",
                                  (json.dumps(metadata),)).lastrowid
            db.execute('UPDATE records SET c0_profile=?,c0_details=NULL WHERE record_id=3', (identity,))
            db.execute('UPDATE records SET c0_sample_id=NULL WHERE record_id=2')
            db.execute('UPDATE records SET c0_native=NULL,c0_value=NULL,c0_changed=0 WHERE record_id=4')
    return path


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_sparse_missing_untimed_and_sample_timestamp_overrides_match_actual_observations(tmp_path, layout, monkeypatch):
    archive, _ = build(tmp_path, layout, count=6)
    make_sparse(archive, layout)
    expected = {channel['key']: expected_coverage(archive, channel['key']) for channel in archive.channels()}
    assert expected[CHANNEL]['count'] == 4
    assert expected[CHANNEL]['untimed_count'] == 1
    assert expected[CHANNEL]['start_ns'] == str(BASE - 2_000_000_000)
    assert archive.observations(CHANNEL, limit=100)[-3]['value'] is None

    def forbidden(*_args, **_kwargs):
        raise AssertionError('Metadata must not read values, evaluate QC, or page observations')

    monkeypatch.setattr(archive, 'observations', forbidden)
    from icyseas_telemetry import compact
    monkeypatch.setattr(compact, 'decode_samples', forbidden)
    result = explorer._metadata(archive)
    assert result['coverage'] == expected
    assert result['streams'][STREAM]['count'] == result['streams'][STREAM]['timed_count'] == 6


def test_metadata_cache_singleflight_and_independent_results(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=10)
    actual = explorer._aggregate_metadata
    calls = []
    counter_lock = Lock()

    def measured(archive):
        with counter_lock:
            calls.append(archive.root)
        time.sleep(0.04)
        return actual(archive)

    monkeypatch.setattr(explorer, '_aggregate_metadata', measured)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: explorer._metadata(archive), range(8)))
    assert len(calls) == 1
    assert all(response == responses[0] for response in responses)
    responses[0]['coverage'][CHANNEL]['count'] = -1
    assert explorer._metadata(archive)['coverage'][CHANNEL]['count'] == 10
    assert len(calls) == 1


def test_metadata_cache_invalidates_on_append_configuration_and_segment_changes(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=2)
    actual = explorer._aggregate_metadata
    calls = []

    def measured(archive):
        calls.append(1)
        return actual(archive)

    monkeypatch.setattr(explorer, '_aggregate_metadata', measured)
    assert explorer._metadata(archive)['coverage'][CHANNEL]['count'] == 2
    assert explorer._metadata(archive)['coverage'][CHANNEL]['count'] == 2
    assert len(calls) == 1
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 4, 'heading': 5}), event_time_ns=BASE + 999_000_000_000)
        writer.seal()
    assert explorer._metadata(archive)['coverage'][CHANNEL]['count'] == 3
    assert len(calls) == 2
    active = archive.root / 'instruments.toml'
    active.write_text(active.read_text().replace('Query integration', 'Updated metadata name'))
    assert explorer._metadata(archive)['archive']['deployment_name'] == 'Updated metadata name'
    assert len(calls) == 3


def test_nonempty_committed_wal_invalidates_cache_while_empty_wal_is_ignored(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=2)
    path = storage.segment_paths(archive.root)[0]
    before = explorer._metadata_fingerprint(archive)
    wal = path.with_name(path.name + '-wal')
    wal.write_bytes(b'')
    assert explorer._metadata_fingerprint(archive) == before
    wal.unlink()
    actual = explorer._aggregate_metadata
    calls = []

    def measured(archive):
        calls.append(1)
        return actual(archive)

    monkeypatch.setattr(explorer, '_aggregate_metadata', measured)
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
        initial = explorer._metadata(archive)
        explorer._metadata(archive)
        assert len(calls) == 1
        db.execute('UPDATE records SET event_time_ns=event_time_ns+1 WHERE record_id=1')
        db.commit()
        assert wal.stat().st_size > 0
        changed = explorer._metadata(archive)
        assert len(calls) == 2
        assert changed['coverage'][CHANNEL]['start_ns'] == str(int(initial['coverage'][CHANNEL]['start_ns']) + 1)
        explorer._metadata(archive)
        assert len(calls) == 2


def test_parquet_footer_fast_path_has_no_value_or_batch_reads(tmp_path, monkeypatch):
    pq = pytest.importorskip('pyarrow.parquet')
    archive, _ = build(tmp_path, count=6)
    archive.compact(tmp_path / 'parquet')
    sealed = Archive.open(tmp_path / 'parquet')

    def forbidden(*_args, **_kwargs):
        raise AssertionError('Complete Parquet footer statistics need no data batches')

    monkeypatch.setattr(pq.ParquetFile, 'iter_batches', forbidden)
    result = explorer._metadata(sealed)
    assert result['coverage'][CHANNEL]['count'] == 6
    assert result['streams'][STREAM]['count'] == 6


def test_parquet_sparse_metadata_fallback_matches_sqlite_without_decoding_values(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    from icyseas_telemetry.columnar import seal_parquet
    from icyseas_telemetry import compact
    archive, _ = build(tmp_path, count=6)
    source = make_sparse(archive, 'compact')
    expected = explorer._sqlite_segment_counts(source)
    parquet = tmp_path / 'sparse.parquet'
    seal_parquet(source, parquet, row_group_size=2)

    def forbidden(*_args, **_kwargs):
        raise AssertionError('Sparse metadata must not decode channel values or QC')

    monkeypatch.setattr(compact, 'decode_samples', forbidden)
    assert explorer._parquet_segment_counts(parquet) == expected
