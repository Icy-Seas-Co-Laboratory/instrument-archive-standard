"""Aborted Explorer requests stop scientific workers without changing results."""
from collections import OrderedDict
import json
from threading import Event
import time

import anyio
from fastapi import HTTPException
import pytest

from icyseas_telemetry import explorer_queries as explorer
from test_explorer_queries import build, BASE, CHANNEL


async def asgi_post(app, path, body, disconnected=None):
    payload = json.dumps(body).encode()
    delivered = False
    sent = []

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {'type': 'http.request', 'body': payload, 'more_body': False}
        if disconnected is not None and disconnected():
            return {'type': 'http.disconnect'}
        await anyio.sleep_forever()

    async def send(message):
        sent.append(message)

    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.4'},
             'http_version': '1.1', 'method': 'POST', 'scheme': 'http',
             'path': path, 'raw_path': path.encode(), 'query_string': b'', 'root_path': '',
             'headers': [(b'content-type', b'application/json'), (b'content-length', str(len(payload)).encode())],
             'client': ('127.0.0.1', 12345), 'server': ('testserver', 80), 'state': {}}
    await app(scope, receive, send)
    return sent


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_real_asgi_disconnect_stops_after_current_observation_page(tmp_path, layout, monkeypatch):
    archive, client = build(tmp_path, layout, count=1200)
    original = archive.observations
    started = Event()
    calls = []

    def page(*args, **kwargs):
        calls.append(1)
        started.set()
        rows = original(*args, **kwargs)
        # Keep a bounded page in progress while ASGI reports the disconnect.
        time.sleep(0.10)
        return rows

    monkeypatch.setattr(archive, 'observations', page)
    monkeypatch.setattr(explorer, 'DISCONNECT_POLL_SECONDS', 0.005)
    messages = anyio.run(lambda: asgi_post(client.app, '/explorer/archives/test/query',
                                          {'channels': [CHANNEL]}, started.is_set))
    assert messages[0]['status'] == 499
    assert len(calls) == 1
    monkeypatch.setattr(archive, 'observations', original)
    # Cancellation is request-local; a subsequent query remains usable.
    response = client.post('/explorer/archives/test/query', json={
        'channels': [CHANNEL], 'start': str(BASE), 'end': str(BASE + 1)})
    assert response.status_code == 200
    assert response.json()['series'][0]['total_points'] == 1


def test_explicit_proxy_safe_cancel_stops_worker_even_without_http_disconnect(tmp_path, monkeypatch):
    archive, client = build(tmp_path, count=1200)
    started = Event()
    original = archive.observations
    calls = []
    monkeypatch.setattr(explorer, '_QUERY_TOKENS', OrderedDict())

    def page(*args, **kwargs):
        calls.append(1)
        started.set()
        rows = original(*args, **kwargs)
        time.sleep(0.10)
        return rows

    monkeypatch.setattr(archive, 'observations', page)
    query_messages = []

    async def exercise():
        async def query():
            query_messages.extend(await asgi_post(client.app, '/explorer/archives/test/query',
                                                  {'channels': [CHANNEL], 'query_id': 'proxy-query-123'}))
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(query)
            with anyio.fail_after(2):
                while not started.is_set():
                    await anyio.sleep(0.001)
            cancelled = await asgi_post(client.app, '/explorer/archives/test/query/cancel',
                                        {'query_id': 'proxy-query-123'})
            assert cancelled[0]['status'] == 200

    anyio.run(exercise)
    assert query_messages[0]['status'] == 499
    assert len(calls) == 1
    entry = explorer._QUERY_TOKENS[('test', 'proxy-query-123')]
    assert entry.stopped.is_set() and not entry.active


def test_cancel_before_query_is_idempotent_archive_scoped_and_skips_all_work(tmp_path, monkeypatch):
    archive, client = build(tmp_path, count=3)
    monkeypatch.setattr(explorer, '_QUERY_TOKENS', OrderedDict())
    body = {'query_id': 'before-query-123'}
    for _ in range(2):
        assert client.post('/explorer/archives/test/query/cancel', json=body).status_code == 200
    # The same opaque ID in another archive namespace is independent.
    assert client.post('/explorer/archives/other/query', json={**body, 'channels': [CHANNEL]}).status_code == 200

    def forbidden(*_args, **_kwargs):
        raise AssertionError('A pre-cancelled query must not scan any observations')

    monkeypatch.setattr(archive, 'observations', forbidden)
    response = client.post('/explorer/archives/test/query', json={**body, 'channels': [CHANNEL]})
    assert response.status_code == 499


def test_token_registry_is_bounded_expires_tombstones_and_keeps_active_tokens(monkeypatch):
    monkeypatch.setattr(explorer, '_QUERY_TOKENS', OrderedDict())
    monkeypatch.setattr(explorer, 'QUERY_TOKEN_LIMIT', 2)
    clock = [100.0]
    monkeypatch.setattr(explorer, 'monotonic', lambda: clock[0])
    active = explorer._register_query_token('archive', 'active-123')
    explorer._cancel_query_token('archive', 'cancelled-123')
    explorer._cancel_query_token('archive', 'cancelled-456')
    assert len(explorer._QUERY_TOKENS) == 2
    assert ('archive', 'active-123') in explorer._QUERY_TOKENS
    assert ('archive', 'cancelled-123') not in explorer._QUERY_TOKENS
    with pytest.raises(HTTPException) as duplicate:
        explorer._register_query_token('archive', 'active-123')
    assert duplicate.value.status_code == 409
    clock[0] += explorer.QUERY_TOKEN_TTL_SECONDS + 1
    explorer._cancel_query_token('archive', 'new-token-123')
    assert ('archive', 'cancelled-456') not in explorer._QUERY_TOKENS
    assert ('archive', 'active-123') in explorer._QUERY_TOKENS
    assert active is explorer._QUERY_TOKENS[('archive', 'active-123')].stopped
    second = explorer._register_query_token('archive', 'new-token-123')
    assert second.is_set()  # The before-registration tombstone survives.
    with pytest.raises(HTTPException) as capacity:
        explorer._register_query_token('archive', 'third-active-123')
    assert capacity.value.status_code == 429


def test_one_pass_reduction_checks_cancellation_at_end_of_scan(tmp_path):
    archive, _ = build(tmp_path, count=3)
    rows = [{**row, 'timestamp_ns': row['event_time_ns']} for row in archive.observations(CHANNEL)]
    stopped = Event()
    scans = []

    def make_rows():
        scans.append(1)
        yield from rows
        stopped.set()

    with pytest.raises(explorer._QueryCancelled):
        explorer._simplify(archive, CHANNEL, make_rows, 12, cancelled=stopped.is_set)
    assert len(scans) == 1


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_dense_timestamp_fallback_honors_cancellation(tmp_path, layout):
    archive, _ = build(tmp_path, layout, count=1001, duplicate=True)
    stopped = Event()
    rows = explorer.iter_observations(archive, CHANNEL, None, None, stopped.is_set)
    assert next(rows)['event_time_ns'] == BASE
    stopped.set()
    with pytest.raises(explorer._QueryCancelled):
        next(rows)


def test_regular_grid_checks_cancellation_before_next_evaluation(tmp_path, monkeypatch):
    archive, _ = build(tmp_path, count=3)
    request = explorer.ExplorerQuery(channels=[CHANNEL], mode='series', start=str(BASE),
                                      end=str(BASE + 20_000_000_000))
    _, left, right, timestamp, step = explorer._prepare(archive, request)
    stopped = Event()
    original = archive.iter_series
    evaluations = []

    def iterator(*args, **kwargs):
        for point in original(*args, **kwargs):
            evaluations.append(point['timestamp_ns'])
            yield point

    monkeypatch.setattr(archive, 'iter_series', iterator)
    rows = explorer._iter_values(archive, CHANNEL, request, left, right, timestamp, step,
                                  cancelled=stopped.is_set)
    next(rows)
    next(rows)
    stopped.set()
    with pytest.raises(explorer._QueryCancelled):
        next(rows)
    assert len(evaluations) == 2


def test_host_task_cancellation_also_signals_abandoned_worker():
    started, finished = Event(), Event()

    class Connected:
        async def is_disconnected(self):
            return False

    def operation(cancelled):
        started.set()
        try:
            while True:
                explorer._check_cancelled(cancelled)
                time.sleep(0.001)
        finally:
            finished.set()

    async def exercise():
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(explorer._cancellable_query, Connected(), operation)
            with anyio.fail_after(2):
                while not started.is_set():
                    await anyio.sleep(0.001)
            tasks.cancel_scope.cancel()
        with anyio.fail_after(2):
            while not finished.is_set():
                await anyio.sleep(0.001)

    anyio.run(exercise)
    assert finished.is_set()
