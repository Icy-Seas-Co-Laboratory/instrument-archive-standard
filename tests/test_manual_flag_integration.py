"""One review snapshot binds plots, pages, caches and reusable CSV exports."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json

from fastapi import HTTPException
import pytest

from icyseas_telemetry.explorer_queries import (
    ExplorerQuery, _csv_rows, _fingerprint, _metadata_fingerprint, _plot_query, _prepare,
)
from icyseas_telemetry.manual_flags import EMPTY_REVISION, load_manual_flags
from test_analysis_integration import (
    BASE, CHANNEL, finish_export, pages, post_query, profile, request, workspace,
)

HIDDEN = 'test.01.heading'


def flag(client, base, **changes):
    revision = client.get(base + '/manual-flags').json()['revision']
    response = client.post(base + '/manual-flags', json={
        'start': str(BASE + 4 * 10**9), 'end': str(BASE + 5 * 10**9),
        'channels': [CHANNEL, HIDDEN], 'flag': 4, 'reason': 'Sensor fouled',
        'reviewer': 'A. Scientist', 'expected_revision': revision, **changes})
    assert response.status_code == 201, response.text
    return response.json()


def hashes(root):
    return {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest() for p in root.rglob('*')
            if p.is_file() and not str(p.relative_to(root)).startswith('analysis/') and p.name != '.writer.lock'}


def test_manual_review_invalidates_plot_cache_but_not_metadata_counts(workspace):
    archive, client, base, _ = workspace
    payload = request(analysis=None, mode='native', start=str(BASE), end=str(BASE + 11 * 10**9))
    original = post_query(client, base, payload)
    original_files = hashes(archive.root)
    metadata_fingerprint = _metadata_fingerprint(archive)
    retrieval_fingerprint = _fingerprint(archive)
    metadata = client.get(base + '/metadata').json()
    saved = flag(client, base)
    assert _metadata_fingerprint(archive) == metadata_fingerprint
    assert _fingerprint(archive) != retrieval_fingerprint
    assert client.get(base + '/metadata').json() == metadata
    plotted = post_query(client, base, payload)
    series = plotted['series'][0]
    assert series['manual_flags_revision'] == saved['revision']
    assert series['manual_flags'] == saved['flags']
    assert original['manual_flags_revision'] == EMPTY_REVISION
    assert [r['qc'] for r in series['rows']] == [1, 4, 1]
    assert series['rows'][1]['original_qc'] == 1
    assert series['rows'][1]['value'] == original['series'][0]['rows'][1]['value']
    hidden = post_query(client, base, {**payload, 'channels': [HIDDEN]})['series'][0]
    assert hidden['rows'][1]['manual_qc'] == 4
    assert hashes(archive.root) == original_files


@pytest.mark.parametrize('processed', [False, True])
def test_plot_page_and_export_share_manual_snapshot_and_evidence(workspace, processed):
    archive, client, base, _ = workspace
    saved = flag(client, base)
    payload = request(analysis=profile().model_dump(mode='json') if processed else None,
                      mode='native', start=str(BASE), end=str(BASE + 11 * 10**9),
                      manual_flags_revision=saved['revision'])
    plotted = post_query(client, base, payload)['series'][0]['rows']
    paged = pages(client, base, payload)
    response = client.post(base + '/exports', json=payload)
    assert response.status_code == 202, response.text
    job = finish_export(client, base, response.json()['job_id'])
    assert job['status'] == 'complete', job
    downloaded = client.get(base + '/exports/' + job['job_id'] + '/download')
    manifest = client.get(base + '/exports/' + job['job_id'] + '/manifest').json()
    exported = list(csv.DictReader(io.StringIO(downloaded.text)))
    assert [r['timestamp_ns'] for r in plotted] == [r['timestamp_ns'] for r in paged] == [r['timestamp_ns'] for r in exported]
    assert [r['qc'] for r in plotted] == [r['qc'] for r in paged] == [int(r['qc']) for r in exported]
    assert {r['manual_flags_revision'] for r in exported} == {saved['revision']}
    assert manifest['manual_flags']['revision'] == saved['revision']
    assert manifest['manual_flags']['flags'] == saved['flags']
    assert manifest['csv']['sha256'] == sha256(downloaded.content).hexdigest()
    assert manifest['csv']['columns'] == list(exported[0])
    flagged = next(r for r in exported if r['manual_qc'])
    assert json.loads(flagged['manual_flags']) == [saved['flag']]
    if not processed:
        assert int(flagged['original_qc']) == 1
    else:
        assert any(r.get('source_manual_flags') for r in paged)


def test_revision_pins_and_pagination_reject_concurrent_review(workspace):
    _, client, base, _ = workspace
    payload = request(analysis=None, mode='native', start=str(BASE), end=str(BASE + 11 * 10**9))
    first = client.post(base + '/observations', json={**payload, 'page_size': 1}).json()
    assert first['next_cursor']
    saved = flag(client, base)
    assert client.post(base + '/observations', json={**payload, 'page_size': 1, 'cursor': first['next_cursor']}).status_code == 409
    for route in ['/query', '/observations', '/exports']:
        stale = client.post(base + route, json={**payload, 'manual_flags_revision': EMPTY_REVISION})
        assert stale.status_code == 409, stale.text
    assert client.post(base + '/query', json={**payload, 'manual_flags_revision': saved['revision']}).status_code == 200
    revised = client.patch(base + '/manual-flags/' + saved['flag']['id'], json={
        'start': saved['flag']['start_ns'], 'end': saved['flag']['end_ns'],
        'channels': saved['flag']['channels'], 'flag': 3, 'reason': 'Boundary reviewed',
        'expected_revision': saved['revision']}).json()
    response = client.post(base + '/manual-flags/' + saved['flag']['id'] + '/retract', json={
        'expected_revision': revised['revision'], 'reason': 'Inspection verified sensor clean'})
    assert response.status_code == 200, response.text
    result = post_query(client, base, payload)
    assert [r['qc'] for r in result['series'][0]['rows']] == [1, 1, 1]
    assert result['series'][0]['manual_flags'] == []
    history = client.get(base + '/manual-flags/' + saved['flag']['id'] + '/history').json()
    assert [e['operation'] for e in history['history']] == ['create', 'revise', 'retract']


def test_frozen_csv_snapshot_and_midquery_conflict(workspace, tmp_path):
    archive, client, base, _ = workspace
    payload = ExplorerQuery.model_validate(request(analysis=None, mode='native', start=str(BASE), end=str(BASE + 11 * 10**9)))
    snapshot = load_manual_flags(archive.root)
    saved = flag(client, base)
    frozen = ''.join(_csv_rows(archive, payload, _prepare(archive, payload), manual_flags=snapshot))
    assert [int(r['qc']) for r in csv.DictReader(io.StringIO(frozen))] == [1, 1, 1]
    changed = False
    def progress(_count):
        nonlocal changed
        if not changed:
            changed = True
            result = client.post(base + '/manual-flags/' + saved['flag']['id'] + '/retract', json={
                'expected_revision': saved['revision'], 'reason': 'Review superseded'})
            assert result.status_code == 200, result.text
    with pytest.raises(HTTPException) as error:
        _plot_query(archive, payload, tmp_path / 'cache-concurrent', progress=progress)
    assert error.value.status_code == 409


def test_duplicate_timestamp_fallback_honors_review(workspace):
    archive, client, base, _ = workspace
    from test_analysis_integration import STREAM
    with archive.writer() as writer:
        for _ in range(1001):
            writer.append(STREAM, json.dumps({'temperature': 7, 'heading': 0}), event_time_ns=BASE + 4 * 10**9)
        writer.seal()
    flag(client, base)
    payload = request(analysis=None, mode='native', start=str(BASE + 4 * 10**9), end=str(BASE + 5 * 10**9))
    rows = post_query(client, base, payload)['series'][0]['rows']
    assert rows and all(row['manual_qc'] == row['qc'] == 4 for row in rows)


def test_export_does_not_publish_after_concurrent_review(workspace, monkeypatch):
    from threading import Event
    from icyseas_telemetry import explorer_queries
    _, client, base, _ = workspace
    started, release = Event(), Event()
    original = explorer_queries._csv_rows
    def paused(*args, **kwargs):
        for chunk in original(*args, **kwargs):
            started.set()
            assert release.wait(10), 'Timed out waiting for the review edit'
            yield chunk
    monkeypatch.setattr(explorer_queries, '_csv_rows', paused)
    response = client.post(base + '/exports', json=request(analysis=None, mode='native'))
    assert response.status_code == 202, response.text
    try:
        assert started.wait(10)
        flag(client, base)
    finally:
        release.set()
    job = finish_export(client, base, response.json()['job_id'])
    assert job['status'] == 'failed' and 'changed' in job['error']
    assert not job['download_url'] and not job['manifest_url']
    assert client.get(base + '/exports/' + job['job_id'] + '/download').status_code == 409
