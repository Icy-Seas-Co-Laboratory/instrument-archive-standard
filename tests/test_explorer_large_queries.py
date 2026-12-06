"""Large selections preserve science while plots, pages and workers stay bounded."""
import json
import time
from threading import Event

import pytest

from icyseas_telemetry import explorer_queries as explorer
from test_explorer_queries import build, query, BASE, CHANNEL, STREAM


def test_multires_summary_reuses_full_range_and_exact_zoom_edges(tmp_path, monkeypatch):
    archive, client = build(tmp_path, count=5000)
    cold = query(client, max_points=60)
    assert cold['total_points'] == 5000 and not cold['cache_hit']
    observed = []
    original = explorer.iter_observations

    def track(*args, **kwargs):
        for row in original(*args, **kwargs):
            observed.append(row['sample_id'])
            yield row

    monkeypatch.setattr(explorer, 'iter_observations', track)
    warm = query(client, max_points=24)
    assert warm['cache_hit'] and warm['total_points'] == 5000
    assert not observed and len(warm['rows']) <= 24
    lo, hi = BASE + 1250 * 10**9, BASE + 1800 * 10**9
    zoom = query(client, start=str(lo), end=str(hi), max_points=60)
    assert zoom['cache_hit'] and zoom['total_points'] == 550
    assert min(row['value'] for row in zoom['rows']) == -999
    assert max(row['value'] for row in zoom['rows']) == 999
    assert len(observed) < 1000
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 7, 'heading': 1}), event_time_ns=hi + 9999999999999)
        writer.seal()
    changed = query(client, max_points=24)
    assert not changed['cache_hit'] and changed['total_points'] == 5001


def test_small_selection_returns_every_observation_even_from_coarse_cache(tmp_path):
    _, client = build(tmp_path, count=1000)
    query(client, max_points=12)
    full = query(client, max_points=1200)
    assert full['returned_points'] == full['total_points'] == 1000
    assert not full['downsampled']


def test_duplicate_timestamp_pagination_exactly_once_and_bound_to_query(tmp_path):
    _, client = build(tmp_path, count=1005, duplicate=True)
    request = {'channels': [CHANNEL], 'mode': 'native', 'page_size': 137}
    identities = []
    cursor = None
    while True:
        response = client.post('/explorer/archives/test/observations', json={**request, 'cursor': cursor})
        assert response.status_code == 200, response.text
        page = response.json()
        identities.extend((row['segment_uuid'], row['sample_id']) for row in page['rows'])
        if not page['has_more']:
            assert page['next_cursor'] is None
            break
        cursor = page['next_cursor']
    assert len(identities) == len(set(identities)) == 1005
    changed = client.post('/explorer/archives/test/observations', json={**request, 'cursor': cursor, 'qc_filter': 'accepted'})
    assert changed.status_code == 409
    tampered = client.post('/explorer/archives/test/observations', json={**request, 'cursor': cursor[:-5] + 'aaaaa'})
    assert tampered.status_code == 422


def test_series_pages_keep_original_grid_and_qc_filter(tmp_path):
    _, client = build(tmp_path, count=3)
    request = {'channels': [CHANNEL], 'mode': 'series', 'start': str(BASE), 'end': str(BASE + 12001),
               'step_seconds': 1e-9, 'page_size': 1000}
    first = client.post('/explorer/archives/test/observations', json=request).json()
    second = client.post('/explorer/archives/test/observations', json={**request, 'cursor': first['next_cursor']}).json()
    assert len(first['rows']) == len(second['rows']) == 1000
    assert int(second['rows'][0]['timestamp_ns']) == BASE + 1000
    assert int(second['rows'][-1]['timestamp_ns']) == BASE + 1999
    accepted = client.post('/explorer/archives/test/observations', json={**request, 'qc_filter': 'accepted'}).json()
    assert all(row['qc'] in {1, 2} for row in accepted['rows'])


def test_cursor_refuses_changed_archive(tmp_path):
    archive, client = build(tmp_path, count=3)
    request = {'channels': [CHANNEL], 'page_size': 1}
    first = client.post('/explorer/archives/test/observations', json=request).json()
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 9, 'heading': 1}), event_time_ns=BASE + 9999)
        writer.seal()
    assert client.post('/explorer/archives/test/observations', json={**request, 'cursor': first['next_cursor']}).status_code == 409


def wait_job(client, job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get('/explorer/archives/test/query/jobs/' + job_id)
        assert response.status_code == 200, response.text
        job = response.json()
        if job['status'] in {'completed', 'failed', 'cancelled'}:
            return job
        time.sleep(.01)
    pytest.fail('Background query did not complete')


def test_async_large_grid_reports_completion_and_prearrival_cancel(tmp_path):
    _, client = build(tmp_path, count=1)
    with client:
        request = {'channels': [CHANNEL], 'mode': 'series', 'start': str(BASE), 'end': str(BASE + 12001),
                   'step_seconds': 1e-9, 'max_points': 24}
        response = client.post('/explorer/archives/test/query/start', json=request)
        assert response.status_code == 202
        job = wait_job(client, response.json()['job_id'])
        assert job['status'] == 'completed', job
        assert job['processed_points'] == job['total_points'] == 12001
        assert len(job['result']['series'][0]['rows']) <= 24
        token = 'cancel-before-start-token'
        client.post('/explorer/archives/test/query/cancel', json={'query_id': token})
        cancelled = client.post('/explorer/archives/test/query/start', json={**request, 'query_id': token}).json()
        assert wait_job(client, cancelled['job_id'])['status'] == 'cancelled'


def test_running_background_query_can_be_cancelled(tmp_path, monkeypatch):
    _, client = build(tmp_path, count=1)
    entered = Event()
    original = explorer._plot_query

    def slow(archive, request, cache, cancelled, progress):
        entered.set()
        while not cancelled():
            time.sleep(.001)
        return original(archive, request, cache, cancelled, progress)

    monkeypatch.setattr(explorer, '_plot_query', slow)
    with client:
        job = client.post('/explorer/archives/test/query/start', json={'channels': [CHANNEL]}).json()
        assert entered.wait(3)
        client.post('/explorer/archives/test/query/jobs/' + job['job_id'] + '/cancel')
        assert wait_job(client, job['job_id'])['status'] == 'cancelled'


def test_cached_zoom_keeps_exact_qc_run_breaks_at_partial_block_joins(tmp_path):
    archive, client = build(tmp_path, count=1500)
    query(client, max_points=60)
    lo, hi = BASE + 480 * 10**9, BASE + 800 * 10**9
    result = query(client, start=str(lo), end=str(hi), max_points=60)
    assert result['cache_hit']
    raw = explorer.iter_observations(archive, CHANNEL, lo, hi)
    expected = {(row['segment_uuid'], row['sample_id']): row['_run']
                for row in explorer._annotate(archive, CHANNEL,
                    ({**row, 'timestamp_ns': row['event_time_ns']} for row in raw), explorer._PolicyInspector(archive))}
    previous = None
    for row in result['rows']:
        run = expected[row['segment_uuid'], row['sample_id']]
        assert row['break_before'] == (previous is None or run != previous)
        previous = run


def test_duplicate_only_cache_reuses_every_count_without_dropping_identities(tmp_path):
    _, client = build(tmp_path, count=1500, duplicate=True)
    cold = query(client, max_points=60)
    warm = query(client, start=str(BASE), end=str(BASE + 1), max_points=24)
    assert warm['cache_hit'] and warm['total_points'] == cold['total_points'] == 1500
    assert len({(row['segment_uuid'], row['sample_id']) for row in warm['rows']}) == len(warm['rows'])


def test_cold_and_warm_overviews_distribute_detail_across_whole_deployment(tmp_path):
    _, client = build(tmp_path, count=20000)
    cold = query(client, max_points=1200)
    warm = query(client, max_points=1200)
    assert not cold['cache_hit'] and warm['cache_hit']
    for overview in (cold, warm):
        assert overview['total_points'] == 20000
        rows = overview['rows']
        quarters = [sum(quarter * 5000 < row['record_id'] <= (quarter + 1) * 5000 for row in rows)
                    for quarter in range(4)]
        assert min(quarters) >= len(rows) * .10, quarters
        assert rows[0]['record_id'] == 1 and rows[-1]['record_id'] == 20000
        assert min(row['value'] for row in rows) == -999
        assert max(row['value'] for row in rows) == 999
