"""Default grouping follows event time across different rates without reordering."""
import json
from pathlib import Path

import pytest

from icyseas_telemetry import Archive, defaults, storage
from icyseas_telemetry.cli import main, parser
from icyseas_telemetry.columnar import _event_groups, parquet_metadata, row_group_policy
from icyseas_telemetry.timeutil import format_ns, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
BASE = parse_ns('2026-01-02T00:00:00Z')
SECOND = 1_000_000_000


def test_export_default_adapts_to_stream_rate_and_preserves_queries(tmp_path):
    pq = pytest.importorskip('pyarrow.parquet')
    archive = Archive.create(tmp_path / 'live', EXAMPLE, storage_layout='compact')
    with archive.writer() as writer:
        assert writer.segment_seconds == 3600
        assert writer.max_segment_bytes == 128 * 1024 * 1024
        for key, rate in [('ctd.01.csv', 16), ('ctd.02.csv', 1)]:
            with writer.batch():
                for i in range(600 * rate):
                    instant = BASE + i * SECOND // rate
                    writer.append(key, f'{format_ns(instant)},2000,34,10\n', acquisition_time_ns=BASE)
        writer.seal()
    expected = archive.at(BASE + 300 * SECOND, ['ctd.01.temperature', 'ctd.02.temperature'])
    result = archive.compact(tmp_path / 'sealed')
    assert result['compression_level'] == 3
    assert result['row_group_policy']['seconds'] == 300
    sealed = Archive.open(tmp_path / 'sealed')
    assert sealed.at(BASE + 300 * SECOND, ['ctd.01.temperature', 'ctd.02.temperature']) == expected
    for path in storage.segment_paths(sealed.root):
        parquet = pq.ParquetFile(path)
        count = 4800 if path.parent.name == 'ctd.01.csv' else 300
        assert [parquet.metadata.row_group(i).num_rows for i in range(parquet.num_row_groups)] == [count, count]
        assert parquet_metadata(path)['row_group_policy']['seconds'] == 300
        # Each group spans at most its five-minute storage interval.
        index = parquet.schema_arrow.names.index('event_time_ns')
        for i in range(parquet.num_row_groups):
            stats = parquet.metadata.row_group(i).column(index).statistics
            assert stats.max - stats.min < 300 * SECOND
    assert sealed.validate()['valid']


def test_time_buckets_keep_late_null_duplicate_and_negative_times():
    times = [-1, 0, 300 * SECOND, None, None, 0, 0, 900 * SECOND]
    rows = [{'record_id': i, 'event_time_ns': time} for i, time in enumerate(times)]
    groups = list(_event_groups(iter(rows), row_group_policy()))
    assert [[row['record_id'] for row in group] for group in groups] == [[0], [1], [2], [3, 4], [5, 6], [7]]
    assert [row for group in groups for row in group] == rows
    # No synthetic rows are added for empty time buckets.
    assert sum(map(len, groups)) == len(rows)


def test_unknown_times_and_fast_streams_have_bounded_groups():
    policy = row_group_policy()
    for time, cap in [(None, defaults.UNTIMED_GROUP_ROWS), (BASE, defaults.MAX_TIME_GROUP_ROWS)]:
        rows = ({'event_time_ns': time} for _ in range(cap + 1))
        assert [len(group) for group in _event_groups(rows, policy)] == [cap, 1]


@pytest.mark.parametrize('options', [
    {'row_group_seconds': 0}, {'row_group_seconds': -1}, {'row_group_seconds': float('nan')},
    {'row_group_seconds': float('inf')}, {'row_group_seconds': True},
    {'row_group_size': 0}, {'row_group_size': 1.5}, {'row_group_size': True},
    {'row_group_size': 2, 'row_group_seconds': 60},
])
def test_bad_grouping_fails_before_creating_snapshot(tmp_path, options):
    with pytest.raises(ValueError):
        Archive.open(EXAMPLE.parent).compact(tmp_path / 'output', **options)
    assert not (tmp_path / 'output').exists()
    assert not (tmp_path / 'output.pending').exists()


def test_cli_interval_default_and_fixed_count_override(tmp_path, capsys):
    pytest.importorskip('pyarrow')
    archive = Archive.create(tmp_path / 'live', EXAMPLE, storage_layout='compact')
    with archive.writer() as writer:
        for i in range(3):
            writer.append('ctd.01.csv', f'{format_ns(BASE+i*SECOND)},2000,34,10\n')
        writer.seal()
    assert main(['compact', str(archive.root), '--output', str(tmp_path / 'default')]) == 0
    assert json.loads(capsys.readouterr().out)['row_group_policy']['seconds'] == 300
    assert main(['compact', str(archive.root), '--output', str(tmp_path / 'fixed'), '--row-group-size', '2']) == 0
    fixed = json.loads(capsys.readouterr().out)
    assert fixed['row_group_policy'] == {'mode': 'rows', 'rows': 2}
    assert fixed['segments'][0]['seal']['row_group_size'] == 2
    with pytest.raises(SystemExit):
        parser().parse_args(['compact', str(archive.root), '--output', str(tmp_path / 'ambiguous'),
                             '--row-group-size', '2', '--row-group-seconds', '60'])
