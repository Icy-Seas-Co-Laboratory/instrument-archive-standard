"""Scientific retrieval stage ordering, boundaries, provenance and bounded reads."""
from __future__ import annotations
import hashlib
import json
import math
from itertools import islice

import pytest
from pydantic import ValidationError

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.analysis import AnalysisProfile, iter_analysis, profile_digest
from icyseas_telemetry.query import QueryCancelledError
from test_query_api import CONFIG

KEY = 'test.01.temperature'
STREAM = 'test.01.data'
BASE = 1767312000000000001
NS = 10**9


def fixture_archive(tmp_path, values, layout='compact'):
    configuration = tmp_path / 'config.toml'
    configuration.write_text(CONFIG)
    archive = Archive.create(tmp_path / 'archive', configuration, storage_layout=layout)
    with archive.writer(segment_seconds=10**8) as writer:
        with writer.batch():
            for acquisition, (seconds, value) in enumerate(values):
                writer.append(STREAM, json.dumps({'temperature': value, 'heading': 0}),
                    event_time_ns=None if seconds is None else BASE + int(seconds * NS),
                    acquisition_time_ns=BASE + acquisition)
        writer.seal()
    return archive


def profile(**settings):
    return AnalysisProfile(name='Reviewed analysis', channels={KEY: settings})


def run(archive, policy, *, start=0, end=11, step=1, mode='series', timestamp=None, **kwargs):
    return list(iter_analysis(archive, KEY, profile=policy, mode=mode,
        start=BASE + int(start * NS) if start is not None else None,
        end=BASE + int(end * NS) if end is not None else None,
        timestamp=BASE + int(timestamp * NS) if timestamp is not None else None,
        step_seconds=step, **kwargs))


@pytest.mark.parametrize('setting', [
    {'smoothing': {'method': 'mean'}},
    {'smoothing': {'method': 'lowpass', 'time_constant_seconds': 2}},
    {'scale': 2}, {'scale': float('nan'), 'output_units': 'V'},
    {'input_qc_flags': [9]},
    {'aggregation': {'window_seconds': 5}, 'interpolation': {'method': 'none'}},
])
def test_invalid_processing_is_rejected_before_retrieval(setting):
    with pytest.raises(ValidationError):
        profile(**setting)


def test_profile_digest_is_stable_and_includes_every_processing_stage():
    original = profile(smoothing={'method': 'mean', 'window_seconds': 10})
    clone = AnalysisProfile.model_validate_json(original.model_dump_json())
    assert profile_digest(original) == profile_digest(clone)
    assert profile_digest(original) != profile_digest(profile(smoothing={'method': 'mean', 'window_seconds': 11}))


@pytest.mark.parametrize('method', ['mean', 'median'])
def test_units_then_smoothing_then_interpolation_then_flags_and_source_preservation(tmp_path, method):
    archive = fixture_archive(tmp_path, [(0, 0), (4, 4), (10, 10)])
    before = {str(path.relative_to(archive.root)): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in archive.root.rglob('*') if path.is_file() and path.name != '.writer.lock'}
    policy = profile(scale=2, offset=10, output_units='converted', smoothing={'method': method, 'window_seconds': 9},
        interpolation={'method': 'linear', 'max_gap_seconds': 20},
        flags={'gross_range': {'fail': [-100, 25]}})
    result = run(archive, policy, start=4, end=11, step=3)
    assert [row['value'] for row in result] == [14, 22, 30]
    assert [row['timestamp_ns'] for row in result] == [BASE + i * NS for i in [4, 7, 10]]
    assert result[-1]['source_qc'] == 1 and result[-1]['output_qc'] == 4
    assert result[-1]['qc'] == 4 and not result[-1]['usable']
    assert result[-1]['output_qc_results']['gross_range']['flag'] == 4
    assert result[0]['analysis_context']['sources'][0]['source_count'] == 2
    assert all(row['analysis_profile_digest'] == profile_digest(policy) for row in result)
    after = {str(path.relative_to(archive.root)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in archive.root.rglob('*') if path.is_file() and path.name != '.writer.lock'}
    assert after == before


def test_centered_filter_reads_past_visible_viewport_and_gives_identical_zoom(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (4, 4), (10, 10)])
    policy = profile(smoothing={'method': 'mean', 'window_seconds': 13}, interpolation={'method': 'nearest', 'max_distance_seconds': 5})
    whole = run(archive, policy)
    zoom = run(archive, policy, start=4, end=5)
    assert zoom[0] == whole[4]
    assert zoom[0]['value'] == pytest.approx(14 / 3)


def test_rejected_native_sample_is_not_removed_before_interpolation(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (5, None), (10, 10)])
    policy = profile(interpolation={'method': 'linear', 'max_gap_seconds': 20})
    result = run(archive, policy, start=4, end=7)
    assert all(row['value'] is None and not row['usable'] for row in result)
    assert any(row['reason'] == 'source_sample_excluded' for row in result)
    assert any(row['source_qc'] == 9 for row in result)


def test_filter_does_not_blend_across_missing_or_gap_boundary(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 1), (1, None), (2, 100), (10, 1000)])
    policy = profile(smoothing={'method': 'mean', 'window_seconds': 40, 'max_gap_seconds': 3},
        interpolation={'method': 'linear', 'max_gap_seconds': 100})
    rows = run(archive, policy, mode='native')
    assert [row['value'] for row in rows] == [1, None, 100, 1000]
    middle = run(archive, policy, start=5, end=6)[0]
    assert middle['value'] is None and middle['reason'] == 'filter_gap_boundary'


def test_elapsed_time_lowpass_irregular_cadence_and_warmup(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 10), (4, 10), (20, 20), (21, 20)])
    policy = profile(smoothing={'method': 'lowpass', 'time_constant_seconds': 2, 'max_gap_seconds': 5,
                               'warmup_seconds': 2}, interpolation={'method': 'nearest', 'max_distance_seconds': 1})
    rows = run(archive, policy, mode='native', end=22)
    assert rows[0]['value'] is None and rows[1]['value'] is None
    assert rows[2]['value'] == pytest.approx(10 * (1 - math.exp(-2)))
    assert rows[3]['value'] is None and rows[4]['value'] is None
    assert rows[3]['analysis_context']['sources'][0]['reset']
    assert rows[3]['analysis_context']['sources'][0]['warmup']
    zoom = run(archive, policy, mode='native', start=4, end=5)
    assert zoom[0] == rows[2]


def test_lowpass_explicit_zero_warmup_and_gap_prevents_interpolation(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 10), (10, 20)])
    policy = profile(smoothing={'method': 'lowpass', 'time_constant_seconds': 2, 'max_gap_seconds': 3,
                               'warmup_seconds': 0}, interpolation={'method': 'linear', 'max_gap_seconds': 20})
    rows = run(archive, policy)
    assert rows[1]['value'] == pytest.approx(10 * (1 - math.exp(-.5)))
    assert rows[5]['value'] is None and rows[5]['reason'] == 'filter_run_boundary'
    assert rows[10]['value'] == 20


def test_output_rate_and_flatline_use_prior_grid_history_across_zoom(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 1), (2, 1), (3, 1), (4, 20)])
    policy = profile(interpolation={'method': 'previous', 'max_age_seconds': 10},
        flags={'rate_of_change': {'fail': 2}, 'flatline': {'window': 3, 'tolerance': 0, 'flag': 3}})
    whole = run(archive, policy, end=5)
    zoom = run(archive, policy, start=3, end=5)
    assert zoom == whole[3:]
    assert whole[3]['output_qc_results']['flatline']['flag'] == 3
    assert whole[4]['output_qc_results']['rate_of_change']['flag'] == 4


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_native_duplicates_and_untimed_records_are_retained(tmp_path, layout):
    archive = fixture_archive(tmp_path, [(None, 3), (0, 1), (0, 2), (1, 4)], layout)
    rows = run(archive, profile(), start=None, end=None, mode='native', include_untimed=True)
    assert len(rows) == 4
    assert rows[0]['timestamp_ns'] is None and rows[0]['native_value'] == 3
    assert [row['native_value'] for row in rows[1:]] == [1, 2, 4]
    assert len({(row['segment_uuid'], row['sample_id']) for row in rows}) == 4
    points = run(archive, profile(), end=1)
    assert points[0]['value'] == 2


@pytest.mark.parametrize('method,expected', [('mean', [1, 5]), ('median', [1, 5]), ('min', [0, 4]), ('max', [2, 6])])
def test_output_aggregation_is_explicit_halfopen_sample_weighted_bins(tmp_path, method, expected):
    archive = fixture_archive(tmp_path, [(0, 0), (2, 2), (4, 4), (6, 6), (8, 8)])
    policy = profile(aggregation={'method': method, 'window_seconds': 4, 'alignment': 'trailing'})
    rows = run(archive, policy, start=4, end=9, step=4)
    assert [row['value'] for row in rows] == expected
    assert all(row['method'] == 'aggregate_' + method for row in rows)
    assert all(row['analysis_context']['sources'][0]['source_count'] == 2 for row in rows)
    with pytest.raises(ValueError, match='Regular series'):
        run(archive, policy, mode='native')


def test_dense_profile_grid_streams_sources_instead_of_seeking_each_target(tmp_path, monkeypatch):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 1)])
    calls = []
    original = storage.ObservationReader.neighbors
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(storage.ObservationReader, 'neighbors', counted)
    rows = run(archive, profile(), start=0, end=1, step=.0001)
    assert len(rows) == 10000
    assert len(calls) == 1
    assert rows[5000]['value'] == .5


def test_cancellation_closes_reader_and_stops_lowpass_history(tmp_path):
    archive = fixture_archive(tmp_path, [(i, i) for i in range(50)])
    stopped = False
    policy = profile(smoothing={'method': 'lowpass', 'time_constant_seconds': 2, 'max_gap_seconds': 3, 'warmup_seconds': 0})
    iterator = iter_analysis(archive, KEY, profile=policy, mode='native', start=None, end=None,
                             cancelled=lambda: stopped)
    assert len(list(islice(iterator, 3))) == 3
    stopped = True
    with pytest.raises(QueryCancelledError):
        next(iterator)


def test_maximum_nanosecond_anchor_keeps_complete_filter_halo(tmp_path):
    archive = fixture_archive(tmp_path, [])
    maximum = 2**63 - 1
    with archive.writer() as writer:
        for index, (timestamp, value) in enumerate([(maximum - 4, 0), (maximum, 10)]):
            writer.append(STREAM, json.dumps({'temperature': value, 'heading': 0}),
                          event_time_ns=timestamp, acquisition_time_ns=index)
        writer.seal()
    policy = profile(smoothing={'method': 'mean', 'window_seconds': .00000001, 'alignment': 'trailing'})
    row = next(iter_analysis(archive, KEY, profile=policy, mode='at', start=None, end=None, timestamp=maximum))
    assert row['timestamp_ns'] == maximum and row['value'] == 5
    assert row['analysis_context']['sources'][0]['source_count'] == 2


def test_qc_context_clamping_preserves_original_grid_phase(tmp_path):
    archive = fixture_archive(tmp_path, [])
    minimum = -(2**63)
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({'temperature': 1, 'heading': 0}),
                      event_time_ns=minimum + 1, acquisition_time_ns=0)
        writer.seal()
    policy = profile(flags={'flatline': {'window': 5}})
    rows = list(iter_analysis(archive, KEY, profile=policy, mode='series', start=minimum + 1,
                             end=minimum + 9, step_seconds=.000000003))
    assert [row['timestamp_ns'] for row in rows] == [minimum + 1, minimum + 4, minimum + 7]


def test_large_duplicate_and_untimed_groups_never_use_growing_offsets(tmp_path, monkeypatch):
    archive = fixture_archive(tmp_path, [(None, 1)] * 1100 + [(0, 2)] * 1100 + [(1, 3)])
    original = storage.ObservationReader.read
    def bounded(*args, **kwargs):
        assert kwargs.get('offset', 0) == 0
        assert kwargs.get('limit', 1000) <= 1000
        return original(*args, **kwargs)
    monkeypatch.setattr(storage.ObservationReader, 'read', bounded)
    rows = run(archive, profile(), start=None, end=None, mode='native', include_untimed=True)
    assert len(rows) == 2201
    assert sum(row['timestamp_ns'] is None for row in rows) == 1100
    assert len({row['sample_id'] for row in rows}) == 2201


def test_shared_reader_stays_open_and_rejects_another_archive(tmp_path):
    first = tmp_path / 'first'; first.mkdir()
    second = tmp_path / 'second'; second.mkdir()
    archive = fixture_archive(first, [(0, 0), (1, 1)])
    other = fixture_archive(second, [(0, 2)])
    with storage.ObservationReader(archive.root) as reader:
        rows = list(archive.iter_series(BASE, BASE + NS, .5, [KEY], reader=reader))
        assert len(rows) == 2
        list(iter_analysis(archive, KEY, profile=profile(), mode='at', start=None, end=None, timestamp=BASE, reader=reader))
        assert reader.read(KEY, limit=1)[0]['value'] == 0
        assert archive.observations(KEY, limit=1, reader=reader)[0]['value'] == 0
        with pytest.raises(ValueError, match='another archive'):
            list(other.iter_series(BASE, BASE + NS, .5, [KEY], reader=reader))
        with pytest.raises(ValueError, match='another archive'):
            list(iter_analysis(other, KEY, profile=profile(), mode='at', start=None, end=None, timestamp=BASE, reader=reader))
        with pytest.raises(ValueError, match='another archive'):
            other.observations(KEY, reader=reader)


def test_failed_source_qc_is_preserved_even_if_explicitly_eligible_and_output_passes(tmp_path):
    configuration = tmp_path / 'config.toml'
    configuration.write_text(CONFIG.replace('units = "degree_Celsius"',
        'units = "degree_Celsius"\n[instruments.streams.channels.qc.gross_range]\nfail = [0, 10]'))
    archive = Archive.create(tmp_path / 'archive', configuration)
    with archive.writer() as writer:
        for index, value in enumerate([0, 20, 2]):
            writer.append(STREAM, json.dumps({'temperature': value, 'heading': 0}),
                          event_time_ns=BASE + index * NS, acquisition_time_ns=index)
        writer.seal()
    policy = profile(input_qc_flags=[1, 2, 4], smoothing={'method': 'mean', 'window_seconds': 3},
                     flags={'gross_range': {'fail': [-100, 100]}})
    row = run(archive, policy, mode='at', timestamp=1)[0]
    assert row['value'] == pytest.approx(22 / 3)
    assert row['output_qc'] == 1 and row['source_qc'] == 4 and row['qc'] == 4
    assert row['usable'] is False
    assert row['source_qc_results'][0]['gross_range']['flag'] == 4
