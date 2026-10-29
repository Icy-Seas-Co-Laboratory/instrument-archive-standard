"""Small fixtures exercise exact chronology and publisher-wide schemas."""
from decimal import Decimal
from pathlib import Path

import pytest

from icyseas_telemetry.dpi_profile import iter_source_records, native_date, native_timestamp_to_ticks, profile_source


def test_exact_timestamp():
    assert native_timestamp_to_ticks('3741300434.105721') == 374130043410572100
    assert native_date(374130043410572100) == '2022-07-22T02:07:14.10572100'
    with pytest.raises(ValueError):
        native_timestamp_to_ticks('3741300434.105721001')


def test_reader_preserves_multiline_raw_records(tmp_path):
    path = tmp_path / 'a.csv'
    raw = b'Time,Label\r\n3741300434.105721,"line1\r\nline2"\r\n\r\n'
    path.write_bytes(raw)
    records = list(iter_source_records(path))
    assert [r.kind for r in records] == ['header', 'data', 'blank']
    assert records[1].line_number == 2
    assert records[2].line_number == 4
    assert records[1].timestamp_native == Decimal('3741300434.105721')
    assert records[1].fields[1] == 'line1\r\nline2'
    assert b''.join(r.raw_bytes for r in records) == raw


def test_full_publisher_profile_handles_rollover_duplicates_and_metadata(tmp_path):
    source = tmp_path / 'source'
    publisher = source / 'GPS Publisher'
    publisher.mkdir(parents=True)
    (source / '.DS_Store').write_bytes(b'\x00metadata')
    (publisher / 'a.csv').write_text('Time,Message Type,UTC DateTime\n3741300434.105721,GPGGA,020718.47\n3741300435.105721,GPGGA,020719.47\n')
    (publisher / 'b.csv').write_text('\n3741300435.105721,GPGGA,020719.47\n3741300433.105721,GPGGA,020717.47\n')
    result = profile_source(source, tmp_path / 'output')
    inventory, timing, schemas = result['inventory'], result['timing'], result['schemas']
    assert inventory['file_count'] == 3
    assert inventory['data_records'] == 4
    info = timing['publishers']['GPS Publisher']
    assert info['duplicate_timestamp_records_excess'] == 1
    assert info['backward_adjacent'] == 1
    assert info['file_boundaries'][0]['interval_seconds'] == '0'
    assert info['gga_gps_minus_native_clock_time_of_day_seconds']['median'] == '4.364279'
    assert schemas['publishers']['GPS Publisher']['canonical_header'] == ['Time', 'Message Type', 'UTC DateTime']
    assert inventory['source_unchanged_during_scan']
    assert (tmp_path / 'output' / 'SOURCE_INVENTORY.md').is_file()


def test_profile_cannot_write_inside_source(tmp_path):
    with pytest.raises(ValueError):
        profile_source(tmp_path, tmp_path / 'profile')
