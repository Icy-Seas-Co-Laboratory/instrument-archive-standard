"""Reviewed rolling-file framing shares TAS parsing without losing first samples."""
from pathlib import Path

import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.timeutil import format_ns, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
BASE = parse_ns('2026-01-02T00:00:00Z')
STREAM = 'ctd.01.csv'
CHANNEL = 'ctd.01.temperature'
HEADER = b'timestamp,temperature_count,salinity,pressure\r\n'


def payload(index):
    return f'{format_ns(BASE + index * 1_000_000_000)},{2000 + index},34.5,12.25\r\n'.encode()


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_reviewed_header_and_headerless_chunks_share_one_stream_without_data_loss(tmp_path, layout):
    archive = Archive.create(tmp_path / 'archive', EXAMPLE, storage_layout=layout)
    configuration = (archive.root / 'instruments.toml').read_bytes()
    first, second, third = (tmp_path / name for name in ('first.csv', 'second.csv', 'third.csv'))
    first.write_bytes(HEADER + payload(0) + payload(1))
    second.write_bytes(b'\r\n' + payload(2) + payload(3))
    third.write_bytes(HEADER + payload(4))
    with archive.writer() as writer:
        with writer.batch():
            assert writer.ingest(STREAM, first, retain_original=True)['records'] == 2
            summary = writer.ingest(STREAM, second, retain_original=True,
                                    has_header=False, skip_blank_lines=True)
            assert summary['records'] == 2
            assert summary['parser_overrides'] == {'has_header': False, 'skip_blank_lines': True}
            # Reset to the immutable stream default for each new source.
            assert writer.ingest(STREAM, third, retain_original=True)['records'] == 1
        writer.seal()
    records = archive.records(STREAM)
    assert len(records) == 5
    assert [row['native_payload'] for row in records] == [payload(index) for index in range(5)]
    assert all(row['parsing_status'] == 'ok' for row in records)
    assert [row['native_value'] for row in archive.observations(CHANNEL)] == list(range(2000, 2005))
    assert [row['event_time_ns'] for row in records] == [BASE + index * 1_000_000_000 for index in range(5)]
    assert records[2]['source_provenance']['ordinal'] == 2
    assert records[3]['source_provenance']['ordinal'] == 3
    assert records[2]['source_provenance']['parser_overrides'] == summary['parser_overrides']
    assert 'parser_overrides' not in records[0]['source_provenance']
    assert 'parser_overrides' not in records[-1]['source_provenance']
    assert (archive.root / 'instruments.toml').read_bytes() == configuration
    assert (archive.root / summary['retained_path']).read_bytes() == second.read_bytes()
    assert archive.validate()['valid']


@pytest.mark.parametrize('layout', ['compact', 'legacy'])
def test_explicit_blank_skipping_checks_first_nonblank_header_and_retains_quoted_empty_fields(tmp_path, layout):
    archive = Archive.create(tmp_path / 'archive', EXAMPLE, storage_layout=layout)
    source = tmp_path / 'chunk.csv'
    quoted = payload(1).replace(b',34.5,', b',"",')
    source.write_bytes(b'\n \t\n' + HEADER + payload(0) + b'\r\n' + quoted)
    with archive.writer() as writer:
        result = writer.ingest(STREAM, source, has_header=True, skip_blank_lines=True)
        writer.seal()
    assert result['records'] == 2
    records = archive.records(STREAM)
    assert [row['native_payload'] for row in records] == [payload(0), quoted]
    assert [row['source_provenance']['ordinal'] for row in records] == [4, 6]
    assert len(archive.observations(CHANNEL)) == 2
    assert archive.observations('ctd.01.salinity')[1]['native_value'] is None


def test_source_override_does_not_turn_bad_headers_into_accepted_data(tmp_path):
    archive = Archive.create(tmp_path / 'archive', EXAMPLE)
    source = tmp_path / 'bad.csv'
    bad = b'wrong,header,names,here\n'
    source.write_bytes(b'\n' + bad + payload(0))
    with archive.writer() as writer:
        assert writer.ingest(STREAM, source, has_header=True, skip_blank_lines=True)['records'] == 2
    records = archive.records(STREAM)
    assert records[0]['native_payload'] == bad
    assert records[0]['parsing_status'] == 'invalid'
    assert records[0]['diagnostics'] == ['parse_error: CSV header does not match configured fieldnames']
    assert len(archive.observations(CHANNEL)) == 1


def test_blank_records_remain_preserved_unless_skipping_is_requested(tmp_path):
    archive = Archive.create(tmp_path / 'archive', EXAMPLE)
    source = tmp_path / 'blank.csv'
    source.write_bytes(b'\n' + payload(0))
    with archive.writer() as writer:
        assert writer.ingest(STREAM, source, has_header=False)['records'] == 2
    records = archive.records(STREAM)
    assert len(records) == 2
    assert records[0]['native_payload'] == b'\n'
    assert records[0]['parsing_status'] == 'invalid'
    assert records[1]['parsing_status'] == 'ok'


@pytest.mark.parametrize('options', [{'has_header': 1}, {'skip_blank_lines': 1},
                                     {'has_header': False}, {'skip_blank_lines': True}])
def test_source_framing_overrides_are_strict_and_csv_only(tmp_path, options):
    archive = Archive.create(tmp_path / 'archive', EXAMPLE)
    source = tmp_path / 'binary.bin'
    source.write_bytes(b'unchanged')
    with archive.writer() as writer:
        with pytest.raises(ValueError):
            writer.ingest('acs.01.binary', source, retain_original=True, **options)
    assert list((archive.root / 'sources').iterdir()) == []
