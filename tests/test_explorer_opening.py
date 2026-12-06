"""Opening an archive uses honest published bounds without scanning its samples."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Event

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry import explorer_queries as explorer
from test_explorer_queries import build, BASE, CHANNEL, STREAM
from test_query_api import CONFIG


def forbid_scan(*_args, **_kwargs):
    raise AssertionError('Opening overview must not aggregate or read source samples')


def clear_memory(archive):
    with explorer._METADATA_CACHE_LOCK:
        explorer._METADATA_CACHE.pop(str(archive.root), None)


def client_for(archive, cache):
    app = FastAPI()
    app.include_router(explorer.create_science_router(lambda _: archive, cache_root=cache))
    return TestClient(app)


def test_overview_is_catalog_only_and_never_invents_channel_counts(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=6)
    path = storage.segment_paths(archive.root)[0]
    # A channel can be sparse even when every stream acquisition is timed.
    with sqlite3.connect(path) as db:
        db.execute('UPDATE records SET c0_sample_id=NULL WHERE record_id=2')
    monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
    monkeypatch.setattr(explorer, '_sqlite_segment_counts', forbid_scan)
    monkeypatch.setattr(explorer, '_parquet_segment_counts', forbid_scan)
    monkeypatch.setattr(storage, 'segment_connection', forbid_scan)
    with client_for(archive, tmp_path / 'cache') as client:
        response = client.get('/explorer/archives/test/metadata?detail=overview')
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['metadata_detail'] == 'overview'
    assert result['coverage_status'] == 'estimated'
    assert result['coverage'][CHANNEL]['count'] is None
    assert result['coverage'][CHANNEL]['untimed_count'] is None
    assert result['coverage'][CHANNEL]['status'] == 'estimated'
    assert result['coverage'][CHANNEL]['start_ns'] == str(BASE)
    assert result['streams'][STREAM]['count'] == 6
    assert result['streams'][STREAM]['published_record_count'] == 6
    assert result['streams'][STREAM]['timed_count'] is None
    assert result['streams'][STREAM]['measured_hz'] is None
    assert 'exact channel coverage' in result['coverage_message']


def test_default_full_remains_exact_and_overview_can_reuse_it(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=6)
    with client_for(archive, tmp_path / 'cache') as client:
        full = client.get('/explorer/archives/test/metadata')
        assert full.status_code == 200
        assert full.json()['metadata_detail'] == 'full'
        assert full.json()['coverage'][CHANNEL]['count'] == 6
        monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
        overview = client.get('/explorer/archives/test/metadata?detail=overview')
        assert overview.status_code == 200
        assert overview.json()['metadata_detail'] == 'overview'
        assert overview.json()['coverage_status'] == 'exact'
        assert overview.json()['coverage'][CHANNEL]['count'] == 6
        assert client.get('/explorer/archives/test/metadata?detail=invalid').status_code == 422


def test_exact_metadata_survives_a_fresh_memory_cache(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=6)
    cache = tmp_path / 'cache'
    first = explorer._metadata(archive, cache)
    assert explorer._metadata_file(archive, cache).is_file()
    clear_memory(archive)
    monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
    restored = explorer._metadata(archive, cache)
    assert restored == first
    clear_memory(archive)
    overview = explorer._metadata_overview(archive, cache)
    assert overview['coverage_status'] == 'exact'
    assert overview['coverage'] == first['coverage']


def test_wire_encoded_calibration_validity_does_not_invalidate_exact_disk_cache(tmp_path, monkeypatch):
    configuration = tmp_path / 'configuration.toml'
    calibration = f'''units = "degree_Celsius"
[instruments.streams.channels.calibration]
id = "identity-metadata"
device_uuid = "00000000-0000-0000-0000-000000000002"
channel_key = "{CHANNEL}"
method = "identity"
input_units = "degree_Celsius"
output_units = "degree_Celsius"
revision = "1"
valid_from = {BASE - 1000}
valid_until = {BASE + 1000}
'''
    configuration.write_text(CONFIG.replace('units = "degree_Celsius"\n', calibration))
    archive = Archive.create(tmp_path / 'archive', configuration)
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 2, 'heading': 0}), event_time_ns=BASE)
        writer.seal()
    cache = tmp_path / 'cache'
    first = explorer._metadata(archive, cache)
    assert first['channels'][0]['calibration']['valid_from'] == str(BASE - 1000)
    clear_memory(archive)
    monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
    assert explorer._metadata(archive, cache) == first


@pytest.mark.parametrize('damage', ['invalid-json', 'invalid-structure', 'wrong-schema'])
def test_corrupt_disk_cache_falls_back_to_real_statistics(tmp_path, monkeypatch, damage):
    archive, _ = build(tmp_path, count=3)
    cache = tmp_path / 'cache'
    explorer._metadata(archive, cache)
    path = explorer._metadata_file(archive, cache)
    value = json.loads(path.read_text())
    if damage == 'invalid-json':
        path.write_text('{incomplete')
    else:
        if damage == 'wrong-schema':
            value['schema_version'] = 999
        else:
            value['metadata']['coverage'][CHANNEL]['count'] = -1
            encoded = json.dumps(value['metadata'], sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
            value['metadata_sha256'] = sha256(encoded).hexdigest()
        path.write_text(json.dumps(value))
    clear_memory(archive)
    original = explorer._aggregate_metadata
    calls = []
    def measured(archive):
        calls.append(1)
        return original(archive)
    monkeypatch.setattr(explorer, '_aggregate_metadata', measured)
    assert explorer._metadata(archive, cache)['coverage'][CHANNEL]['count'] == 3
    assert calls == [1]
    assert json.loads(path.read_text())['schema_version'] == explorer._METADATA_DISK_SCHEMA


@pytest.mark.parametrize('changed', ['config', 'segment', 'catalog', 'wal'])
def test_persisted_exact_coverage_invalidates_without_triggering_a_scan_on_open(tmp_path, monkeypatch, changed):
    archive, _ = build(tmp_path, count=3)
    cache = tmp_path / 'cache'
    explorer._metadata(archive, cache)
    clear_memory(archive)
    if changed == 'config':
        path = archive.root / 'instruments.toml'
        path.write_bytes(path.read_bytes() + b'\n')
    elif changed == 'wal':
        segment = storage.segment_paths(archive.root)[0]
        segment.with_name(segment.name + '-wal').write_bytes(b'committed-wal-change-marker')
    else:
        path = archive.root / 'catalog.sqlite' if changed == 'catalog' else storage.segment_paths(archive.root)[0]
        with sqlite3.connect(path) as db:
            if changed == 'catalog':
                db.execute('UPDATE segments SET record_count=record_count+1')
            else:
                db.execute('UPDATE records SET event_time_ns=event_time_ns+1 WHERE record_id=1')
    monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
    monkeypatch.setattr(storage, 'segment_connection', forbid_scan)
    result = explorer._metadata_overview(archive, cache)
    assert result['coverage_status'] == 'estimated'
    assert result['coverage'][CHANNEL]['count'] is None


@pytest.mark.parametrize('catalog', ['missing', 'invalid', 'malformed-row'])
def test_missing_or_invalid_catalog_keeps_opening_available_without_scanning(tmp_path, monkeypatch, catalog):
    archive, _ = build(tmp_path, count=3)
    path = archive.root / 'catalog.sqlite'
    if catalog == 'missing':
        path.unlink()
    elif catalog == 'invalid':
        path.write_bytes(b'not a sqlite catalog')
    else:
        with sqlite3.connect(path) as db:
            db.execute('UPDATE segments SET min_event_time_ns=max_event_time_ns+1')
    monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
    monkeypatch.setattr(storage, 'segment_connection', forbid_scan)
    result = explorer._metadata_overview(archive)
    assert result['coverage_status'] == 'unknown'
    assert result['coverage'][CHANNEL]['start_ns'] is None
    assert result['coverage'][CHANNEL]['count'] is None
    assert 'Load detailed coverage' in result['coverage_message']


def test_overview_never_waits_for_an_inflight_exact_scan(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=3)
    cache = tmp_path / 'cache'
    original = explorer._aggregate_metadata
    entered, release = Event(), Event()
    def blocked(archive):
        entered.set()
        assert release.wait(5)
        return original(archive)
    monkeypatch.setattr(explorer, '_aggregate_metadata', blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        exact = pool.submit(explorer._metadata, archive, cache)
        try:
            assert entered.wait(2)
            overview = pool.submit(explorer._metadata_overview, archive, cache)
            result = overview.result(timeout=2)
            assert not release.is_set()
            assert result['coverage_status'] == 'estimated'
        finally:
            release.set()
        assert exact.result(timeout=5)['coverage'][CHANNEL]['count'] == 3


def test_persistent_metadata_cache_is_bounded_by_count_and_bytes(tmp_path, monkeypatch):
    cache = tmp_path / 'cache'
    monkeypatch.setattr(explorer, '_METADATA_DISK_FILES', 2)
    for index in range(3):
        folder = tmp_path / str(index)
        folder.mkdir()
        archive, _ = build(folder, count=2)
        explorer._metadata(archive, cache)
    assert len(list((cache / 'metadata').glob('*.json'))) == 2
    first_size = sum(path.stat().st_size for path in (cache / 'metadata').glob('*.json'))
    monkeypatch.setattr(explorer, '_METADATA_DISK_BYTES', first_size // 2 + 100)
    folder = tmp_path / 'last'
    folder.mkdir()
    archive, _ = build(folder, count=2)
    explorer._metadata(archive, cache)
    files = list((cache / 'metadata').glob('*.json'))
    assert explorer._metadata_file(archive, cache) in files
    assert sum(path.stat().st_size for path in files) <= explorer._METADATA_DISK_BYTES


def test_symbolic_link_cache_folder_is_ignored_without_external_writes(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=3)
    cache, outside = tmp_path / 'cache', tmp_path / 'outside'
    cache.mkdir()
    outside.mkdir()
    (cache / 'metadata').symlink_to(outside, target_is_directory=True)
    result = explorer._metadata(archive, cache)
    assert result['coverage'][CHANNEL]['count'] == 3
    assert not list(outside.iterdir())


def test_retired_streams_and_channels_keep_catalog_bounds_and_persistent_exact_stats(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=3)
    active = archive.root / 'instruments.toml'
    changed = CONFIG.split('[[instruments.streams.channels]]\nkey = "test.01.heading"')[0]
    changed = changed.replace('key = "test.01.data"', 'key = "test.01.replacement"')
    changed = changed.replace('00000000-0000-0000-0000-000000000004', '00000000-0000-0000-0000-000000000005')
    active.write_text(changed)
    cache = tmp_path / 'cache'
    overview = explorer._metadata_overview(archive, cache)
    assert overview['coverage_status'] == 'estimated'
    assert overview['coverage']['test.01.heading']['start_ns'] == str(BASE)
    assert overview['coverage'][CHANNEL]['start_ns'] == str(BASE)
    assert overview['streams'][STREAM]['published_record_count'] == 3
    full = explorer._metadata(archive, cache)
    assert full['coverage']['test.01.heading']['count'] == 3
    clear_memory(archive)
    monkeypatch.setattr(explorer, '_aggregate_metadata', forbid_scan)
    assert explorer._metadata(archive, cache) == full
