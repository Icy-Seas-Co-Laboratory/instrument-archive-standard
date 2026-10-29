"""Compact event storage preserves scientific values and derives stateless QC."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from icyseas_telemetry import compact, storage
from icyseas_telemetry.config import Config, parse_config
from icyseas_telemetry.dpi_registry import build_configuration


@pytest.fixture
def config():
    return parse_config(build_configuration(publisher_directories=['CTD 1 Publisher']).encode())


def connection(config, stream='ctd.01.samples'):
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    compact.create_schema(db, config, stream)
    db.commit()
    return db


def record(i=1, **overrides):
    result = dict(record_id=i, acquisition_number=i, acquisition_time_ns=100+i,
                  event_time_ns=1000+i, receive_time_ns=2000+i,
                  source_timestamp=json.dumps(str(3741293410+i)), source_sequence=i,
                  clock_id='labview_acquisition_clock_unverified', timestamp_basis='acquisition',
                  timestamp_uncertainty_ns=None, native_payload=b'native\x00bytes\r\n',
                  payload_encoding='utf-8', source_provenance=json.dumps({
                      'source_name': 'a.csv', 'ordinal': i, 'retained_path': 'sources/a.csv',
                      'sha256': 'a'*64, 'extra': {'status': 'original'}}),
                  parsing_status='ok', diagnostics='[]')
    result.update(overrides)
    return result


def sample(i=1, value=12.5, native=12.5, kind='float64', native_kind=None,
           channel='ctd.01.temperature', **overrides):
    value_fields = storage.encode_value(value, kind)
    native_fields = storage.encode_value(native, native_kind or kind)
    result = dict(sample_id=i, record_id=1, channel_key=channel, event_time_ns=1001,
                  qc=4, qc_results={'old_temporal_policy': {'flag': 4, 'reason': 'not persisted'}},
                  qc_evaluation_state='evaluated', calibration_revision=None, processing_version='0.1.0')
    result.update(dict(zip(('value_type','value_integer','value_real','value_text','value_blob'), value_fields)))
    result.update(dict(zip(('native_type','native_integer','native_real','native_text','native_blob'), native_fields)))
    result.update(overrides)
    return result


def normalized_record(row):
    row = dict(row)
    row['source_provenance'] = json.loads(row['source_provenance'])
    return row


def test_roundtrip_identity_changed_missing_absent_and_invalid(config):
    with closing(connection(config)) as db:
        compact.insert_record(db, record(1), [sample()])
        compact.insert_record(db, record(2), [sample(2, value=None, native=14, event_time_ns=1002)])
        compact.insert_record(db, record(3, parsing_status='invalid', diagnostics='["bad framing"]'), [])
        db.commit()
        assert compact.is_compact(db)
        physical = db.execute('SELECT * FROM records ORDER BY record_id').fetchall()
        assert physical[0]['c0_value'] is None and physical[0]['c0_changed'] == 0
        assert physical[1]['c0_value'] is None and physical[1]['c0_changed'] == 1
        assert physical[2]['c0_sample_id'] is None
        assert normalized_record(compact.decode_record(db, physical[0])) == normalized_record(record())
        rows = list(compact.iter_samples(db))
        assert [storage.decode_value(row) for row in rows] == [12.5, None]
        assert [storage.decode_value(row, 'native') for row in rows] == [12.5, 14]
        assert [row['qc'] for row in rows] == [2, 9]
        assert 'old_temporal_policy' not in rows[0]['qc_results']
        columns = {row['name'] for row in db.execute('PRAGMA table_info(records)')}
        assert not any('_qc' in name for name in columns)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('samples','qc_results')").fetchone()
        assert 'old_temporal_policy' not in str(compact.load_schema(db))
        assert compact.segment_stats(db)['sample_count'] == 2


def test_binary_array_and_uint64_cells_remain_exact(config):
    example = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    arrays = parse_config(example.read_bytes())
    with closing(connection(arrays, 'acs.01.binary')) as db:
        values = [0.25, -2.5, 100.125]
        original = sample(kind='float32_array', channel='acs.01.spectrum', value=values, native=values)
        compact.insert_record(db, record(), [original])
        db.commit()
        decoded = next(compact.iter_samples(db))
        assert decoded['native_blob'] == original['native_blob']
        assert decoded['value_blob'] == original['value_blob']
        assert storage.decode_value(decoded) == values
    data = config.model_dump(mode='json')
    stream = data['instruments'][0]['streams'][0]
    stream['channels'] = [stream['channels'][0]]
    stream['channels'][0]['value_type'] = 'uint64'
    stream['parser']['types']['temperature'] = 'uint64'
    integers = Config.model_validate(data)
    with closing(connection(integers)) as db:
        original = sample(kind='uint64', value=2**64-1, native=2**64-1)
        compact.insert_record(db, record(), [original])
        db.commit()
        decoded = next(compact.iter_samples(db))
        assert storage.decode_value(decoded) == 2**64-1
        assert decoded['native_blob'] == original['native_blob']


def test_time_filters_pagination_and_null_times_do_not_count_absent_channels(config):
    with closing(connection(config)) as db:
        for i, event in enumerate((20, 10, 10, None, 30), start=1):
            compact.insert_record(db, record(i, event_time_ns=event),
                [] if i == 2 else [sample(i, event_time_ns=event)])
        db.commit()
        selected = list(compact.iter_samples(db, ['ctd.01.temperature'], start=10, end=30, limit=1, offset=1))
        assert [row['sample_id'] for row in selected] == [1]
        assert [row['sample_id'] for row in compact.iter_samples(db, ['ctd.01.temperature'], reverse=True, limit=2)] == [5, 1]
        assert list(compact.iter_samples(db, ['unknown.channel'])) == []
        assert len(list(compact.iter_samples(db, max_record_id=3))) == 2
        assert len(list(compact.iter_samples(db, start=2003, end=2005, time_basis='receive'))) == 2


def test_rollback_does_not_reuse_cached_uncommitted_dictionary_or_sample_ids(config):
    with closing(connection(config)) as db:
        compact.insert_record(db, record(diagnostics='["discard me"]'), [sample(sample_id=None)])
        assert compact.decode_record(db, db.execute('SELECT * FROM records').fetchone())['diagnostics'] == '["discard me"]'
        db.rollback()
        # Begin explicitly to ensure rollback safety does not rely on noticing
        # an outside-transaction state at the next insert.
        db.execute('BEGIN')
        compact.insert_record(db, record(diagnostics='["keep me"]'), [sample(sample_id=None)])
        db.commit()
        assert next(compact.iter_records(db))['diagnostics'] == '["keep me"]'
        assert next(compact.iter_samples(db))['sample_id'] == 1


def test_inline_exceptions_bound_metadata_and_preserve_diagnostics(config):
    with closing(connection(config)) as db:
        for i in range(1, 280):
            compact.insert_record(db, record(i, diagnostics=json.dumps([f'unique diagnostic {i}'])), [sample(i, event_time_ns=1000+i)])
        db.commit()
        assert db.execute("SELECT COUNT(*) FROM compact_dictionary WHERE kind='record'").fetchone()[0] == 256
        assert db.execute('SELECT COUNT(*) FROM records WHERE record_details IS NOT NULL').fetchone()[0] == 23
        assert db.execute("SELECT COUNT(*) FROM compact_dictionary WHERE kind='source'").fetchone()[0] == 1
        assert list(compact.iter_records(db))[-1]['diagnostics'] == '["unique diagnostic 279"]'


def test_source_reference_keeps_offsets_and_rejects_unresolvable_payload(config):
    with closing(connection(config)) as db:
        with pytest.raises(ValueError, match='referenced payload'):
            compact.insert_record(db, record(native_payload=None), [])
        compact.insert_record(db, record(native_payload=None, source_byte_offset=12, source_byte_length=25), [sample()])
        db.commit()
        result = next(compact.iter_records(db))
        assert result['native_payload'] is None
        assert result['source_byte_offset'] == 12 and result['source_byte_length'] == 25


def test_footer_metadata_uses_whitelisted_schema_and_same_decoder(config):
    with closing(connection(config)) as db:
        compact.insert_record(db, record(), [sample()])
        db.commit()
        metadata = {'tables': [dict(name=name, sql=sql, rows=[list(row) for row in db.execute(f'SELECT * FROM {name}')])
            for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name!='records'")]}
        physical = dict(db.execute('SELECT * FROM records').fetchone())
        with closing(compact.create_metadata_connection(metadata)) as reader:
            assert normalized_record(compact.decode_record(reader, physical)) == normalized_record(record())
            assert storage.decode_value(next(compact.decode_samples(reader, physical))) == 12.5
            with pytest.raises(sqlite3.OperationalError):
                reader.execute('DELETE FROM compact_dictionary')
        metadata['tables'][0]['sql'] = 'DROP TABLE records'
        with pytest.raises(ValueError, match='schema'):
            compact.create_metadata_connection(metadata)


def test_migration_preserves_ids_typed_values_and_source_bytes_without_touching_original(config, tmp_path):
    source = tmp_path/'legacy.sqlite'
    destination = tmp_path/'compact.sqlite'
    with closing(sqlite3.connect(source)) as db:
        db.executescript(storage.SCHEMA)
        db.execute('INSERT INTO segment_meta VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   ('9e46c0c2-cce7-4468-926b-7433fbc5136b','ctd.01.samples','stream','ctd.01','device','installation','a'*64,1,1,0,'0.1.0'))
        for i, sample_id in ((10,90),(20,17)):
            original = record(i)
            db.execute(f"INSERT INTO records ({','.join(original)}) VALUES ({','.join('?' for _ in original)})", list(original.values()))
            measured = sample(sample_id, record_id=i, event_time_ns=1000+i)
            measured.pop('qc_results')
            db.execute(f"INSERT INTO samples ({','.join(measured)}) VALUES ({','.join('?' for _ in measured)})", list(measured.values()))
        db.commit()
    checksum = storage.digest_file(source)
    result = compact.migrate_segment(source, destination, config, batch_size=1)
    assert result['record_count'] == 2 and result['sample_count'] == 2
    assert storage.digest_file(source) == checksum
    with storage.connect_read(destination) as db:
        assert [row['record_id'] for row in compact.iter_records(db)] == [10,20]
        assert [row['sample_id'] for row in compact.iter_samples(db)] == [90,17]
        assert [storage.decode_value(row) for row in compact.iter_samples(db)] == [12.5,12.5]
        assert all(row['native_payload'] == record()['native_payload'] for row in compact.iter_records(db))
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    with pytest.raises(ValueError, match='new destination'):
        compact.migrate_segment(source, source, config)


@pytest.mark.parametrize('method,coefficients,expected', [
    ('affine', [0.01, -5.0], 15.0),
    ('polynomial', [-5.0, 0.01, 0.000001], 19.0),
])
def test_lazy_calibration_reproduces_exact_materialized_value_and_revision(method, coefficients, expected):
    example = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    data = parse_config(example.read_bytes()).model_dump(mode='json')
    definition = data['instruments'][0]['streams'][0]['channels'][0]
    definition['calibration']['method'] = method
    definition['calibration']['coefficients'] = coefficients
    calibrated = Config.model_validate(data)
    with closing(connection(calibrated, 'ctd.01.csv')) as db:
        measured = sample(value=expected, native=2000, native_kind='int32',
                          calibration_revision='illustrative-2026-01')
        compact.insert_record(db, record(), [measured])
        db.commit()
        physical = db.execute('SELECT * FROM records').fetchone()
        assert physical['c0_changed'] == 2 and physical['c0_value'] is None
        reconstructed = next(compact.iter_samples(db))
        assert storage.decode_value(reconstructed) == expected
        assert storage.decode_value(reconstructed, 'native') == 2000
        assert reconstructed['calibration_revision'] == 'illustrative-2026-01'
        assert 'rate_of_change' not in reconstructed['qc_results']
        assert 'flatline' not in reconstructed['qc_results']


def test_materialized_custom_processing_is_kept_when_not_identical_to_calibration():
    example = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    calibrated = parse_config(example.read_bytes())
    with closing(connection(calibrated, 'ctd.01.csv')) as db:
        custom = sample(value=15.000000000000002, native=2000, native_kind='int32',
                        calibration_revision='illustrative-2026-01')
        compact.insert_record(db, record(), [custom])
        db.commit()
        assert db.execute('SELECT c0_changed FROM records').fetchone()[0] == 1
        assert storage.decode_value(next(compact.iter_samples(db))) == 15.000000000000002


@pytest.mark.parametrize('event', [None, 1001])
def test_lazy_calibration_preserves_inapplicable_null_and_native_value(event):
    example = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    data = parse_config(example.read_bytes()).model_dump(mode='json')
    data['instruments'][0]['streams'][0]['channels'][0]['calibration']['valid_from'] = '2026-01-02T00:00:00Z'
    calibrated = Config.model_validate(data)
    with closing(connection(calibrated, 'ctd.01.csv')) as db:
        compact.insert_record(db, record(event_time_ns=event), [sample(
            value=None, native=2000, native_kind='int32', event_time_ns=event)])
        db.commit()
        assert db.execute('SELECT c0_changed,c0_value FROM records').fetchone()[:] == (2,None)
        measured = next(compact.iter_samples(db))
        assert storage.decode_value(measured) is None
        assert storage.decode_value(measured, 'native') == 2000
        assert measured['calibration_revision'] is None and measured['qc'] == 9


def test_lazy_array_calibration_keeps_original_float32_and_derives_float64():
    example = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    data = parse_config(example.read_bytes()).model_dump(mode='json')
    instrument = next(item for item in data['instruments'] if item['key'] == 'acs.01')
    definition = instrument['streams'][0]['channels'][0]
    definition['value_type'] = 'float64_array'
    definition['calibration'] = dict(id='array-test', device_uuid=instrument['device_uuid'],
        channel_key=definition['key'], method='affine', coefficients=[2.0,1.0],
        input_units=definition['units'], output_units=definition['units'], revision='array-v1')
    calibrated = Config.model_validate(data)
    with closing(connection(calibrated, 'acs.01.binary')) as db:
        measured = sample(value=[1.5,-4.0], native=[0.25,-2.5], kind='float64_array',
            native_kind='float32_array', channel='acs.01.spectrum', calibration_revision='array-v1')
        compact.insert_record(db, record(), [measured])
        db.commit()
        assert db.execute('SELECT c0_changed FROM records').fetchone()[0] == 2
        actual = next(compact.iter_samples(db))
        assert actual['native_blob'] == measured['native_blob']
        assert actual['value_blob'] == measured['value_blob']


def test_parquet_footer_roundtrip_uses_same_sample_decoder(config, tmp_path):
    pytest.importorskip('pyarrow')
    from icyseas_telemetry.columnar import seal_parquet, open_parquet_metadata, iter_physical_rows
    source, sealed = tmp_path/'live.sqlite', tmp_path/'sealed.parquet'
    with closing(sqlite3.connect(source)) as db:
        db.row_factory = sqlite3.Row
        compact.create_schema(db, config, 'ctd.01.samples')
        db.execute('INSERT INTO segment_meta VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            ('9e46c0c2-cce7-4468-926b-7433fbc5136b','ctd.01.samples','stream','ctd.01',
             'device','installation','a'*64,1,1,1,'0.2.0'))
        compact.insert_record(db, record(), [sample()])
        db.commit()
    result = seal_parquet(source, sealed, row_group_size=1)
    assert result['records'] == 1
    with closing(open_parquet_metadata(sealed)) as metadata:
        physical = next(iter_physical_rows(sealed))
        assert normalized_record(compact.decode_record(metadata, physical)) == normalized_record(record())
        measured = next(compact.decode_samples(metadata, physical))
        assert storage.decode_value(measured) == 12.5
        assert measured['qc'] == 2
        assert measured['sample_id'] == 1
