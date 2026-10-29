"""Explorer adapter integration uses real legacy and compact TAS archives."""
import base64
import csv
import io
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.explorer_queries import create_science_router, iter_observations, wire
from icyseas_telemetry.timeutil import parse_ns
from test_query_api import CONFIG

BASE = parse_ns('2026-01-02T00:00:00.000000001Z')
CHANNEL = 'test.01.temperature'
STREAM = 'test.01.data'


def build(tmp_path, layout='compact', count=3, duplicate=False, fail_all=False):
    configuration = tmp_path / 'config.toml'
    configuration.write_text(CONFIG.replace('units = "degree_Celsius"', '''units = "degree_Celsius"
[instruments.streams.channels.qc.gross_range]
fail = [-100, 100]'''))
    archive = Archive.create(tmp_path / 'archive', configuration, storage_layout=layout)
    with archive.writer(segment_seconds=1e6) as writer:
        with writer.batch():
            for index in range(count):
                offset = index if index < count // 2 else index + 100
                timestamp = BASE if duplicate else BASE + offset * 1_000_000_000
                value = 1000 if fail_all else 999 if index == count // 3 else -999 if index == count // 3 + 1 else index % 10
                writer.append(STREAM, json.dumps({'temperature': value, 'heading': index % 360}),
                              event_time_ns=timestamp, receive_time_ns=timestamp + 100,
                              acquisition_time_ns=BASE + index)
        writer.seal()
    app = FastAPI()
    app.include_router(create_science_router(lambda _: archive))
    return archive, TestClient(app)


def query(client, **options):
    response = client.post('/explorer/archives/test/query', json={'channels': [CHANNEL], **options})
    assert response.status_code == 200, response.text
    return response.json()['series'][0]


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_real_archive_metadata_native_and_exact_record_identity(tmp_path, layout):
    archive, client = build(tmp_path, layout)
    metadata = client.get('/explorer/archives/test/metadata').json()
    original = archive.observations(CHANNEL)
    assert metadata['coverage'][CHANNEL] == {'start_ns': str(BASE),
        'end_ns': str(original[-1]['event_time_ns'] + 1), 'count': 3, 'untimed_count': 0}
    assert metadata['streams'][STREAM]['count'] == 3
    assert metadata['coverage_end_semantics'] == 'exclusive'
    plotted = query(client)
    assert plotted['total_points'] == 3
    for row, expected in zip(plotted['rows'], original):
        assert row['event_time_ns'] == str(expected['event_time_ns'])
        assert row['native_value'] == expected['native_value']
        assert row['qc_results'] == expected['qc_results']
        assert row['method'] == 'native'
    row = plotted['rows'][0]
    params = {key: row[key] for key in ('segment_uuid', 'record_id')}
    params['stream'] = STREAM
    record = client.get('/explorer/archives/test/record', params=params)
    assert record.status_code == 200, record.text
    record = record.json()
    assert json.loads(base64.b64decode(record['native_payload']))['temperature'] == row['native_value']
    assert record['observations'][0]['record_id'] == row['record_id']
    assert record['payload_truncated'] is False
    params['segment_uuid'] = 'wrong'
    assert client.get('/explorer/archives/test/record', params=params).status_code == 404


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_evaluated_modes_preserve_authoritative_semantics_and_ns(tmp_path, layout):
    archive, client = build(tmp_path, layout, count=6)
    instant = BASE + 500_000_000
    for mode in ('at', 'latest'):
        row = query(client, mode=mode, timestamp=str(instant))['rows'][0]
        expected = archive.at(instant, [CHANNEL])[0] if mode == 'at' else archive.latest(CHANNEL, instant)
        for key, value in wire(expected).items():
            assert row[key] == value
        assert all(isinstance(timestamp, str) for timestamp in row['source_timestamps_ns'])
    result = query(client, mode='series', start=str(BASE), end=str(BASE + 3_000_000_000), step_seconds=0.5)
    assert result['total_points'] == 6
    expected = archive.series(BASE, BASE + 3_000_000_000, step_seconds=0.5, channels=[CHANNEL])
    assert [row['value'] for row in result['rows']] == [point['values'][0]['value'] for point in expected]
    assert client.post('/explorer/archives/test/query', json={'channels': [CHANNEL], 'mode': 'at'}).status_code == 422
    assert client.post('/explorer/archives/test/query', json={'channels': ['unknown']}).status_code == 404
    assert client.post('/explorer/archives/test/query', json={'channels': [CHANNEL], 'start': 'bad'}).status_code == 422


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_downsample_keeps_extrema_gaps_and_export_is_full_resolution(tmp_path, layout):
    archive, client = build(tmp_path, layout, count=2200)
    plotted = query(client, max_points=60)
    rows = plotted['rows']
    assert plotted['downsampled']
    assert plotted['total_points'] == 2200
    assert len(rows) <= 60
    assert min(row['value'] for row in rows) == -999
    assert max(row['value'] for row in rows) == 999
    assert any(row['qc'] == 4 for row in rows)
    gap = next(row for row in rows if row['timestamp_ns'] == str(BASE + 1200 * 1_000_000_000))
    assert gap['break_before'] and gap['data_gap']
    exported = client.get('/explorer/archives/test/export.csv', params={'channels': CHANNEL})
    assert exported.status_code == 200
    csv_rows = list(csv.DictReader(io.StringIO(exported.text)))
    assert len(csv_rows) == 2200
    assert csv_rows[0]['timestamp_ns'] == str(BASE)
    assert {'native_value', 'units', 'qc', 'method', 'status'} <= csv_rows[0].keys()
    assert sum(row['qc'] == '4' for row in csv_rows) == 2


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_duplicate_timestamp_page_boundary_does_not_drop_records(tmp_path, layout):
    archive, client = build(tmp_path, layout, count=1005, duplicate=True)
    rows = list(iter_observations(archive, CHANNEL, None, None))
    assert len(rows) == 1005
    assert len({(row['segment_uuid'], row['sample_id']) for row in rows}) == 1005
    plotted = query(client, max_points=24)
    assert plotted['total_points'] == 1005
    assert len(plotted['rows']) <= 24
    params = [('channels', CHANNEL), ('start', str(BASE)), ('end', str(BASE + 1))]
    exported = client.get('/explorer/archives/test/export.csv', params=params)
    assert len(list(csv.DictReader(io.StringIO(exported.text)))) == 1005


def test_dense_anomalies_are_explicit_and_cannot_connect_across_omitted_flags(tmp_path):
    _, client = build(tmp_path, count=120, fail_all=True)
    result = query(client, max_points=12)
    assert result['omitted_anomalies'] == 120 - len(result['rows'])
    assert result['omitted_anomaly_counts']['4'] == result['omitted_anomalies']
    assert all(row['break_before'] for row in result['rows'])
    assert len(result['rows']) <= 12


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_bounded_record_preview_and_duplicate_identity(tmp_path, layout):
    archive, client = build(tmp_path, layout, count=3, duplicate=True)
    # Duplicate event timestamps cannot identify a record; its segment and ID do.
    second = archive.observations(CHANNEL)[1]
    params = {'stream': STREAM, 'segment_uuid': second['segment_uuid'], 'record_id': second['record_id']}
    record = client.get('/explorer/archives/test/record', params=params).json()
    assert json.loads(base64.b64decode(record['native_payload']))['temperature'] == second['native_value']
    assert all(row['record_id'] == second['record_id'] for row in record['observations'])
    assert isinstance(record['source_provenance'], dict)
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 7, 'heading': 1, 'comment': 'x' * 500_000}),
                      event_time_ns=BASE + 1_000_000_000)
        writer.seal()
    large = archive.observations(CHANNEL)[-1]
    params.update(segment_uuid=large['segment_uuid'], record_id=large['record_id'])
    response = client.get('/explorer/archives/test/record', params=params)
    assert response.status_code == 200, response.text
    record = response.json()
    assert record['payload_truncated']
    assert record['payload_size_bytes'] > 500_000
    assert len(base64.b64decode(record['native_payload'])) == 16_384
    assert len(response.content) < 60_000


def test_empty_archive_and_streamed_export_validation(tmp_path):
    _, client = build(tmp_path, count=0)
    result = query(client)
    assert result['rows'] == []
    assert result['total_points'] == 0
    metadata = client.get('/explorer/archives/test/metadata').json()
    assert metadata['coverage'][CHANNEL] == {'start_ns': None, 'end_ns': None, 'count': 0, 'untimed_count': 0}
    invalid = client.get('/explorer/archives/test/export.csv', params={'channels': 'unknown'})
    assert invalid.status_code == 404
    missing_timestamp = client.get('/explorer/archives/test/export.csv', params={'channels': CHANNEL, 'mode': 'at'})
    assert missing_timestamp.status_code == 422


def test_parquet_archive_matches_live_query_and_record(tmp_path):
    pytest.importorskip('pyarrow')
    live, _ = build(tmp_path, count=24)
    live.compact(tmp_path / 'sealed')
    archive = Archive.open(tmp_path / 'sealed')
    app = FastAPI()
    app.include_router(create_science_router(lambda _: archive))
    client = TestClient(app)
    result = query(client)
    assert result['total_points'] == 24
    assert result['rows'][0]['processing_policy']['qc_source'] == 'dynamic'
    row = result['rows'][0]
    response = client.get('/explorer/archives/test/record', params={
        'stream': STREAM, 'segment_uuid': row['segment_uuid'], 'record_id': row['record_id']})
    assert response.status_code == 200, response.text
    assert response.json()['observations'][0]['native_value'] == row['native_value']


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_untimed_observations_export_and_identity_remain_available(tmp_path, layout):
    archive, client = build(tmp_path, layout, count=1)
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 12, 'heading': 14}))
        writer.seal()
    native = archive.observations(CHANNEL)
    assert native[0]['event_time_ns'] is None
    metadata = client.get('/explorer/archives/test/metadata').json()
    assert metadata['coverage'][CHANNEL]['untimed_count'] == 1
    assert query(client)['total_points'] == 1
    exported = client.get('/explorer/archives/test/export.csv', params={'channels': CHANNEL})
    rows = list(csv.DictReader(io.StringIO(exported.text)))
    assert len(rows) == 2
    assert rows[0]['timestamp_ns'] == ''
    record = client.get('/explorer/archives/test/record', params={
        'stream': STREAM, 'segment_uuid': native[0]['segment_uuid'], 'record_id': native[0]['record_id']})
    assert record.status_code == 200, record.text
    assert record.json()['observations'][0]['event_time_ns'] is None
    assert record.json()['observations'][0]['value'] == 12


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_retained_original_record_preview_reads_the_exact_source_slice(tmp_path, layout):
    archive, client = build(tmp_path, layout, count=0)
    source = tmp_path / 'original.jsonl'
    source.write_text(json.dumps({'temperature': 12, 'heading': 14, 'comment': 'x' * 500_000}) + '\n')
    with archive.writer() as writer:
        writer.ingest(STREAM, source, retain_original=True)
        writer.seal()
    row = archive.records()[0]
    response = client.get('/explorer/archives/test/record', params={
        'stream': STREAM, 'segment_uuid': row['segment_uuid'], 'record_id': row['record_id']})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['payload_size_bytes'] == len(row['native_payload'])
    assert result['payload_truncated']
    assert base64.b64decode(result['native_payload']) == row['native_payload'][:16_384]
    assert result['observations'][0]['value'] == 12


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_inspector_reports_frozen_processing_policy_after_configuration_revision(tmp_path, layout, monkeypatch):
    archive, client = build(tmp_path, layout, count=3)
    old = archive.observations(CHANNEL)[1]
    active = archive.root / 'instruments.toml'
    calibration = '''[instruments.streams.channels.calibration]
id = "new-calibration"
device_uuid = "00000000-0000-0000-0000-000000000002"
channel_key = "test.01.temperature"
method = "affine"
coefficients = [2, 1]
input_units = "degree_Celsius"
output_units = "degree_Celsius"
revision = "new-revision"
'''
    revised = active.read_text().replace('fail = [-100, 100]', 'fail = [-1000, 1000]')
    revised = revised.replace('max_gap_seconds = 15', 'max_gap_seconds = 30')
    revised = revised.replace('[instruments.streams.channels.qc.gross_range]',
                              calibration + '[instruments.streams.channels.qc.gross_range]')
    active.write_text(revised)
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 3, 'heading': 4}),
                      event_time_ns=BASE + 200_000_000_000)
        writer.seal()
    metadata = client.get('/explorer/archives/test/metadata').json()
    current = next(channel for channel in metadata['channels'] if channel['key'] == CHANNEL)
    assert current['calibration']['method'] == 'affine'
    assert current['qc']['gross_range']['fail'] == [-1000, 1000]
    calls = []
    original_policy = archive._policy

    def inspect_policy(*args, **kwargs):
        calls.append(args[1].get('config_digest'))
        return original_policy(*args, **kwargs)

    monkeypatch.setattr(archive, '_policy', inspect_policy)
    rows = query(client)['rows']
    # The immutable definition is resolved once per digest for the whole plot,
    # shared by gap annotations and provenance serialization.
    assert len(calls) == len(set(row['config_digest'] for row in rows)) == 2
    frozen = next(row for row in rows if row['record_id'] == old['record_id'] and
                  row['segment_uuid'] == old['segment_uuid'])
    policy = frozen['processing_policy']
    assert policy['config_digest'] == old['config_digest']
    assert policy['calibration'] is None
    assert policy['qc']['gross_range']['fail'] == [-100, 100]
    assert policy['interpolation']['max_gap_seconds'] == 15
    assert policy['qc_source'] == ('dynamic' if layout == 'compact' else 'archived')
    assert frozen['qc'] == 4
    assert rows[-1]['processing_policy']['calibration']['revision'] == 'new-revision'
    evaluated = query(client, mode='at', timestamp=str(old['event_time_ns']))['rows'][0]
    assert evaluated['source_policies'][0]['source_record'] == evaluated['source_records'][0]
    assert evaluated['source_policies'][0]['processing_policy'] == policy
    record = client.get('/explorer/archives/test/record', params={
        'stream': STREAM, 'segment_uuid': old['segment_uuid'], 'record_id': old['record_id']}).json()
    assert record['observations'][0]['processing_policy'] == policy


def test_regular_plot_rejects_excessive_grid_before_evaluating_and_csv_can_stream(tmp_path, monkeypatch):
    archive, client = build(tmp_path, count=1)
    evaluated = []
    original_at = archive.at

    def evaluate_grid(*args, **kwargs):
        evaluated.append(args[0])
        return original_at(*args, **kwargs)

    monkeypatch.setattr(archive, 'at', evaluate_grid)
    response = client.post('/explorer/archives/test/query', json={
        'channels': [CHANNEL, 'test.01.heading'], 'mode': 'series',
        'start': str(BASE), 'end': str(BASE + 5001), 'step_seconds': 0.000000001,
        'max_points': 12})
    assert response.status_code == 422
    assert '10000 evaluated values' in response.json()['detail']
    assert evaluated == []
    # Plot guards must not become a resolution limit on a streamed export.
    from icyseas_telemetry.explorer_queries import ExplorerQuery, _prepare, _csv_rows
    request = ExplorerQuery(channels=[CHANNEL], mode='series', start=str(BASE),
                            end=str(BASE + 10001), step_seconds=0.000000001)
    prepared = _prepare(archive, request)
    stream = _csv_rows(archive, request, prepared)
    assert 'channel,timestamp_ns' in next(stream)
    assert str(BASE) in next(stream)
    assert evaluated == [BASE]
    stream.close()


def test_calibration_applicability_timestamps_are_also_js_safe():
    result = wire({'processing_policy': {'calibration': {'valid_from': BASE, 'valid_until': BASE + 1}},
                   'timestamp_ns': BASE, 'step_seconds': 1})
    assert result['processing_policy']['calibration'] == {'valid_from': str(BASE), 'valid_until': str(BASE + 1)}
    assert result['timestamp_ns'] == str(BASE)
    assert result['step_seconds'] == 1


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
@pytest.mark.parametrize(('kind', 'unsafe'), [('int64', 9007199254740993),
                                             ('int64', -9007199254740993),
                                             ('uint64', 18446744073709551615)])
def test_unsafe_scientific_integers_have_exact_browser_and_csv_representation(tmp_path, layout, kind, unsafe):
    configuration = tmp_path / 'integers.toml'
    configuration.write_text(CONFIG.replace('temperature = "float64"', f'temperature = "{kind}"')
                             .replace('value_type = "float64"', f'value_type = "{kind}"', 1))
    archive = Archive.create(tmp_path / 'integers', configuration, storage_layout=layout)
    with archive.writer() as writer:
        with writer.batch():
            for index, value in enumerate((unsafe, 2**53 - 1, 42)):
                writer.append(STREAM, json.dumps({'temperature': value, 'heading': 1}),
                              event_time_ns=BASE + index * 1_000_000_000)
        writer.seal()
    app = FastAPI()
    app.include_router(create_science_router(lambda _: archive))
    client = TestClient(app)
    assert archive.observations(CHANNEL)[0]['value'] == unsafe
    rows = query(client)['rows']
    for field in ('value', 'native_value'):
        assert rows[0][field] == str(unsafe)
        assert rows[0][field + '_encoding'] == 'decimal_integer'
        assert rows[1][field] == 2**53 - 1
        assert rows[2][field] == 42
        assert field + '_encoding' not in rows[1]
        assert field + '_encoding' not in rows[2]
    exact = query(client, mode='at', timestamp=str(BASE))['rows'][0]
    assert exact['value'] == str(unsafe)
    assert exact['value_encoding'] == 'decimal_integer'
    record = client.get('/explorer/archives/test/record', params={
        'stream': STREAM, 'segment_uuid': rows[0]['segment_uuid'], 'record_id': rows[0]['record_id']}).json()
    assert record['observations'][0]['native_value'] == str(unsafe)
    assert record['observations'][0]['native_value_encoding'] == 'decimal_integer'
    exported = client.get('/explorer/archives/test/export.csv', params={'channels': CHANNEL})
    values = list(csv.DictReader(io.StringIO(exported.text)))
    assert values[0]['value'] == values[0]['native_value'] == str(unsafe)
    assert values[1]['value'] == str(2**53 - 1)


def test_integer_wire_rules_do_not_coerce_safe_values_booleans_or_metadata_thresholds():
    unsafe = 9007199254740993
    result = wire({'value': [unsafe, -unsafe, 42, True], 'native_value': 42,
                   'threshold': unsafe, 'qc': {'fail': [unsafe, -unsafe]}})
    assert result['value'] == [str(unsafe), str(-unsafe), 42, True]
    assert result['native_value'] == 42
    assert 'native_value_encoding' not in result
    assert result['threshold'] == unsafe
    assert result['qc']['fail'] == [unsafe, -unsafe]
    assert wire({'value': True, 'native_value': False}) == {'value': True, 'native_value': False}
