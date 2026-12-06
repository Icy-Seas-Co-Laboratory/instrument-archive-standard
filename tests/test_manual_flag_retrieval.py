"""Manual scientific review overlays are consistent across retrieval paths."""
import hashlib

import pytest

from icyseas_telemetry import storage
from icyseas_telemetry.manual_flags import (
    EMPTY_REVISION, FlagRequest, ManualFlagStore, RetractRequest, load_manual_flags,
)
from test_analysis_engine import BASE, KEY, NS, fixture_archive, profile, run


def mark(archive, start, end, flag=4, channels=None):
    return ManualFlagStore(archive).save(FlagRequest(
        start=BASE + start * NS, end=BASE + end * NS, channels=channels or [KEY],
        flag=flag, reason='Sensor fouled', expected_revision=load_manual_flags(archive.root).revision))


def source_hashes(archive):
    return {str(p.relative_to(archive.root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in archive.root.rglob('*') if p.is_file() and
            not str(p.relative_to(archive.root)).startswith('analysis/') and p.name != '.writer.lock'}


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_native_boundaries_overlap_original_qc_and_source_preservation(tmp_path, layout):
    archive = fixture_archive(tmp_path, [(None, 99), (0, 0), (1, 1), (2, 2), (3, 3)], layout)
    original = archive.observations(KEY)
    records = archive.records()
    before = source_hashes(archive)
    first = mark(archive, 1, 3, 3)
    second = mark(archive, 2, 3, 4)
    rows = archive.observations(KEY)
    assert [row['value'] for row in rows] == [row['value'] for row in original]
    assert [row['qc'] for row in rows] == [row['qc'] for row in original[:2]] + [3, 4, 1]
    assert 'manual_flags' not in rows[0]  # Unknown event time cannot match.
    assert rows[2]['original_qc'] == rows[3]['original_qc'] == 1
    assert {f['id'] for f in rows[3]['manual_flags']} == {first['flag']['id'], second['flag']['id']}
    assert archive.records() == records
    assert source_hashes(archive) == before
    assert archive.observations('test.01.heading')[2]['qc'] != 4


def test_original_scalar_series_and_latest_honor_flags(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (5, 5), (10, 10)])
    mark(archive, 5, 6)
    at = archive.at(BASE + 5 * NS, [KEY])[0]
    series = list(archive.iter_series(BASE + 5 * NS, BASE + 6 * NS, 1, [KEY]))[0]['values'][0]
    assert at == series
    assert at['value'] == 5 and at['manual_qc'] == 4 and not at['usable']
    assert at['original_source_qc'] == 1 and at['source_manual_flags']
    latest = archive.latest(KEY, BASE + 5 * NS)
    assert latest['manual_qc'] == 4 and not latest['usable']


def test_original_interpolation_cannot_bridge_declared_gap(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (10, 10)])
    saved = mark(archive, 2, 4)
    row = archive.at(BASE + 5 * NS, [KEY])[0]
    assert row['value'] is None and row['qc'] == 9
    assert row['reason'] == 'manual_flag_boundary'
    assert row['source_manual_flags'] == [saved['flag']]
    assert 'manual_flags' not in row
    assert 'manual_qc' not in row  # The output is outside the flagged interval.


def test_missing_keeps_precedence_while_manual_reason_remains_explicit(tmp_path):
    archive = fixture_archive(tmp_path, [(0, None)])
    mark(archive, 0, 1)
    native = archive.observations(KEY)[0]
    assert native['qc'] == native['original_qc'] == 9 and native['manual_qc'] == 4
    processed = run(archive, profile(), mode='at', timestamp=0)[0]
    assert processed['qc'] == 9 and processed['manual_qc'] == 4
    assert processed['manual_flags'][0]['reason'] == 'Sensor fouled'


@pytest.mark.parametrize('method', ['nearest', 'previous', 'linear'])
def test_declared_period_blocks_interpolation_even_without_acquisitions(tmp_path, method):
    archive = fixture_archive(tmp_path, [(0, 0), (10, 10)])
    saved = mark(archive, 2, 4)
    policy = profile(interpolation={'method': method, 'max_gap_seconds': 20,
                                    'max_distance_seconds': 20, 'max_age_seconds': 20})
    target = 5 if method != 'nearest' else 3
    row = run(archive, policy, mode='at', timestamp=target)[0]
    assert row['value'] is None and not row['usable']
    assert row['reason'] == 'manual_flag_boundary'
    assert row['source_manual_flags'] == [saved['flag']]
    if target == 3:
        assert row['manual_qc'] == 4 and row['qc'] == 9
    else:
        assert 'manual_flags' not in row and 'manual_qc' not in row


@pytest.mark.parametrize('method', ['mean', 'median', 'lowpass'])
def test_manual_fail_resets_filters_before_bad_values_can_contaminate_output(tmp_path, method):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 10000), (2, 20), (3, 20)])
    mark(archive, 1, 2)
    smoothing = {'method': method, 'window_seconds': 20} if method != 'lowpass' else {
        'method': 'lowpass', 'time_constant_seconds': 10, 'max_gap_seconds': 30, 'warmup_seconds': 0}
    rows = run(archive, profile(smoothing=smoothing), mode='native')
    assert rows[1]['value'] is None and rows[1]['manual_qc'] == 4
    assert rows[1]['original_source_qc'] == 1
    assert rows[2]['value'] == rows[3]['value'] == 20
    assert rows[0]['value'] == 0


@pytest.mark.parametrize('method', ['mean', 'median', 'lowpass'])
def test_declared_period_with_no_samples_splits_filter_runs(tmp_path, method):
    archive = fixture_archive(tmp_path, [(0, 0), (10, 100)])
    mark(archive, 2, 4)
    smoothing = {'method': method, 'window_seconds': 40} if method != 'lowpass' else {
        'method': 'lowpass', 'time_constant_seconds': 10, 'max_gap_seconds': 30, 'warmup_seconds': 0}
    rows = run(archive, profile(smoothing=smoothing), mode='native')
    assert [r['value'] for r in rows] == [0, 100]


def test_permitted_suspect_contributors_stay_flagged_outside_manual_period(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 10), (2, 20)])
    flag = mark(archive, 1, 2, 3)
    policy = profile(input_qc_flags=[1, 2, 3], smoothing={'method': 'mean', 'window_seconds': 5},
                     flags={'gross_range': {'fail': [-100, 100]}})
    rows = run(archive, policy, mode='native')
    assert rows[0]['value'] == 10 and rows[0]['source_qc'] == 3
    assert rows[0]['original_source_qc'] == 1 and rows[0]['output_qc'] == 1
    assert rows[0]['qc'] == 3 and not rows[0]['usable']
    assert [r['id'] for r in rows[0]['source_manual_flags']] == [flag['flag']['id']]
    assert 'manual_qc' not in rows[0]


def test_reader_snapshot_stable_after_retraction_and_can_be_replayed(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 1), (2, 2)])
    saved = mark(archive, 1, 2)
    snapshot = load_manual_flags(archive.root)
    with storage.ObservationReader(archive.root) as reader:
        before = archive.observations(KEY, reader=reader)
        ManualFlagStore(archive).retract(saved['flag']['id'], RetractRequest(
            expected_revision=saved['revision'], reason='Sensor inspection cleared this period'))
        assert archive.observations(KEY, reader=reader) == before
        assert reader.manual_flags.revision == saved['revision']
    assert archive.observations(KEY)[1]['qc'] == 1
    with storage.ObservationReader(archive.root, manual_flags=snapshot) as replay:
        assert archive.observations(KEY, reader=replay)[1]['qc'] == 4
        assert archive.at(BASE + NS, [KEY], reader=replay)[0]['manual_qc'] == 4
        assert archive.latest(KEY, BASE + NS, reader=replay)['manual_qc'] == 4
        assert replay.read(KEY)[1]['qc'] == 4  # External context stays open.
    assert load_manual_flags(archive.root, saved['revision']).revision == snapshot.revision


def test_empty_archive_snapshot_leaves_legacy_rows_unchanged(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0)])
    assert load_manual_flags(archive.root).revision == EMPTY_REVISION
    row = archive.observations(KEY)[0]
    assert not any('manual' in field or 'original_qc' in field for field in row)


def test_scalar_multichannel_operation_loads_one_snapshot(tmp_path, monkeypatch):
    archive = fixture_archive(tmp_path, [(0, 0)])
    import icyseas_telemetry.manual_flags as annotations
    original = annotations.load_manual_flags
    calls = []

    def load(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(annotations, 'load_manual_flags', load)
    archive.at(BASE, [KEY, 'test.01.heading'])
    assert len(calls) == 1


def test_sparse_dense_original_grids_share_annotation_semantics_and_snapshot(tmp_path):
    archive = fixture_archive(tmp_path, [(i, i) for i in range(100)])
    saved = mark(archive, 50, 51)
    dense = list(archive.iter_series(BASE, BASE + 100 * NS, 1, [KEY]))
    sparse = list(archive.iter_series(BASE, BASE + 100 * NS, 50, [KEY]))
    assert sparse[1] == dense[50]
    iterator = archive.iter_series(BASE + 50 * NS, BASE + 51 * NS, .5, [KEY])
    first = next(iterator)['values'][0]
    ManualFlagStore(archive).retract(saved['flag']['id'], RetractRequest(
        expected_revision=saved['revision'], reason='Cleared'))
    second = next(iterator)['values'][0]
    assert first['manual_flags_revision'] == second['manual_flags_revision'] == saved['revision']
    assert first['manual_qc'] == second['manual_qc'] == 4


def test_lowpass_accumulates_permitted_manual_contributors_outside_period(tmp_path):
    archive = fixture_archive(tmp_path, [(0, 0), (1, 10), (2, 20)])
    saved = mark(archive, 1, 2, 3)
    policy = profile(input_qc_flags=[1, 2, 3], smoothing={
        'method': 'lowpass', 'time_constant_seconds': 1, 'max_gap_seconds': 5, 'warmup_seconds': 0})
    rows = run(archive, policy, mode='native')
    assert rows[-1]['source_qc'] == 3 and rows[-1]['original_source_qc'] == 1
    assert [r['id'] for r in rows[-1]['source_manual_flags']] == [saved['flag']['id']]
    assert 'manual_qc' not in rows[-1]
