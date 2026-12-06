"""Source-derived fixtures exercise real publisher mapping and full reconciliation."""
import json
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3

from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.api import create_app
from icyseas_telemetry.config import Channel, Config
from icyseas_telemetry.dpi_convert import convert, reconcile
from icyseas_telemetry.dpi_registry import PUBLISHERS, build_configuration
from icyseas_telemetry.timeutil import labview_ns

FIRST = b'3741293410.40489101,12.4745000000000008,0.24257999999999999,-0.214,-0.212527038,1.67700000000000005,1458.85699999999997\r\n'


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    publisher = root / "CTD 1 Publisher"
    publisher.mkdir(parents=True)
    header = PUBLISHERS["CTD 1 Publisher"].header.encode() + b'\r\n'
    (publisher / '001.csv').write_bytes(header + FIRST + FIRST)
    # Rollover inherits publisher schema, not a new file-local header.
    (publisher / '002.csv').write_bytes(b'\r\n' + FIRST.replace(b'3741293410.40489101', b'3741293411.40489101'))
    return root


def test_full_conversion_reconciliation_and_unknown_metadata(source, tmp_path):
    output = tmp_path / "assessment"
    result = convert(source, output, time_reference="labview-utc", batch_size=2)
    assert result["imported_records"] == 3
    checks = reconcile(source, output)
    assert checks["passed"] and checks["records"] == 3 and checks["samples"] == 18
    archive = Archive.open(output / "archive")
    assert len(archive.instruments()) == 1
    assert archive.instruments()[0]["manufacturer"] is None
    samples = archive.observations("ctd.01.temperature")
    assert samples[0]["native_value"] == samples[0]["value"] == 12.4745
    assert samples[0]["units"] is None and samples[0]["calibration_revision"] is None
    assert samples[0]["qc"] == 2 and samples[0]["qc_results"]["scientific_review"]["flag"] == 2
    assert samples[0]["event_time_ns"] == labview_ns('3741293410.40489101')
    assert len(archive.observations("ctd.01.temperature", start=samples[0]["event_time_ns"], end=samples[-1]["event_time_ns"])) == 2
    assert archive.at(samples[0]["event_time_ns"] + 1, ["ctd.01.temperature"])[0]["reason"] == "no_exact_observation"
    with TestClient(create_app(archive.root)) as client:
        assert client.get('/v1/channels').status_code == 200
        response = client.get('/v1/observations', params={'channel': 'ctd.01.temperature'})
        assert response.status_code == 200 and response.json()[0]['units'] is None
    moved = tmp_path / "elsewhere"
    shutil.copytree(archive.root, moved)
    shutil.rmtree(archive.root)
    reopened = Archive.open(moved)
    assert reopened.validate()['valid']
    assert reopened.records('ctd.01.samples')[0]['native_payload'] == FIRST
    (moved / 'catalog.sqlite').unlink()
    assert reopened.records('ctd.01.samples')[0]['source_timestamp'] == '3741293410.40489101'
    assert reopened.rebuild_index() >= 1


def test_unresolved_clock_preserves_native_timestamp_without_inventing_event(source, tmp_path):
    output = tmp_path / 'unresolved'
    convert(source, output)
    assert reconcile(source, output)['passed']
    archive = Archive.open(output / 'archive')
    records = archive.records('ctd.01.samples')
    assert all(r['event_time_ns'] is None for r in records)
    assert records[0]['source_timestamp'] == '3741293410.40489101'
    assert 'unresolved_time_reference' in records[0]['diagnostics'][0]
    assert archive.latest('ctd.01.temperature')['status'] == 'unavailable'


def test_reconciliation_detects_changed_source_and_bad_provenance(source, tmp_path):
    output = tmp_path / 'assessment'
    convert(source, output, time_reference='labview-utc')
    path = storage.segment_paths(output / 'archive')[0]
    with sqlite3.connect(path) as db:
        row = db.execute('SELECT record_id,source_provenance FROM records LIMIT 1').fetchone()
        provenance = json.loads(row[1]); provenance['ordinal'] = 999
        db.execute('UPDATE records SET source_provenance=? WHERE record_id=?', (json.dumps(provenance), row[0]))
    result = reconcile(source, output)
    assert not result['passed']
    assert any('source_file_hash_and_ordinal' in e for e in result['errors'])
    original = source / 'CTD 1 Publisher/001.csv'
    original.write_bytes(original.read_bytes().replace(b'12.4745000000000008', b'12.4746000000000008'))
    assert any('source hash changed' in e for e in reconcile(source, output)['errors'])


def test_reconciliation_binds_values_to_source_records_with_duplicate_times(source, tmp_path):
    original = source / 'CTD 1 Publisher/001.csv'
    header = PUBLISHERS['CTD 1 Publisher'].header.encode() + b'\r\n'
    second = FIRST.replace(b'12.4745000000000008', b'13.4745000000000008')
    original.write_bytes(header + FIRST + second)
    output = tmp_path / 'assessment'
    convert(source, output, time_reference='labview-utc')
    archive = Archive.open(output / 'archive')
    path = storage.segment_paths(archive.root)[0]
    # Model an internally consistent writer defect: the payloads and values
    # are all present, but the first two records' sample associations are wrong.
    # Equal event times mean source/sample timestamp validation cannot find it.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('UPDATE samples SET record_id=record_id+1000 WHERE record_id IN (1,2)')
        db.execute('UPDATE samples SET record_id=1003-record_id WHERE record_id IN (1001,1002)')
    Path(str(path) + '.sha256').write_text(storage.digest_file(path) + '\n')
    storage.update_catalog(archive.root, path)

    result = reconcile(source, output)
    assert result['archive_validation']['valid']
    assert not result['passed']
    checks = result['streams']['ctd.01.samples']['checks']
    assert not checks['every_typed_value_channel_and_qc']
    assert all(value for name, value in checks.items() if name != 'every_typed_value_channel_and_qc')


def test_schema_mismatch_and_output_inside_source_fail_safely(source, tmp_path):
    with pytest.raises(ValueError, match='separate'):
        convert(source, source / 'output')
    path = source / 'CTD 1 Publisher/001.csv'
    path.write_bytes(path.read_bytes().replace(b'Temperature', b'Something Else'))
    with pytest.raises(ValueError, match='Unreviewed header'):
        convert(source, tmp_path / 'bad')
    assert not (tmp_path / 'bad/archive').exists()


def test_labview_decimal_precision_and_explicit_unknown_states():
    assert labview_ns('3741300434.105721') == 1658455634105721000
    assert labview_ns('2082844800.000000001') == 1
    with pytest.raises(ValueError, match='sub-nanosecond'):
        labview_ns('2082844800.0000000001')
    config = Config.model_validate(__import__('tomllib').loads(build_configuration()))
    assert config.instruments[0].manufacturer is None
    channel = Channel(key='test.value', input_field='value', value_type='float64', qc={'status': 'not_evaluated'})
    from icyseas_telemetry.qc import QCProcessor
    processor = QCProcessor()
    assert processor.evaluate(channel, 12, 0)[0] == 2
    assert processor.evaluate(channel, None, 1)[0] == 9


def test_malformed_rows_are_preserved_and_reconciled(source, tmp_path):
    path = source / 'CTD 1 Publisher/002.csv'
    with path.open('ab') as file:
        file.write(b'not-a-clock,not-a-number,0.2,1,2,3,4\r\n')
        file.write(b'broken\r\n')
    output = tmp_path / 'malformed'
    converted = convert(source, output, time_reference='labview-utc')
    assert converted['imported_records'] == 5
    result = reconcile(source, output)
    assert result['passed']
    archive = Archive.open(output / 'archive')
    records = archive.records('ctd.01.samples')
    assert sum(r['parsing_status'] == 'invalid' for r in records) == 1
    assert any(r['source_timestamp'] == 'not-a-clock' and r['event_time_ns'] is None for r in records)
    assert any(r['qc'] == 9 for r in archive.observations('ctd.01.temperature'))


def test_new_source_files_are_not_silently_ignored_by_reconciliation(source, tmp_path):
    output = tmp_path / 'membership'
    convert(source, output, time_reference='labview-utc')
    (source / 'unexpected.txt').write_text('new unaccounted source')
    result = reconcile(source, output)
    assert not result['passed']
    assert any('membership changed' in error for error in result['errors'])


@pytest.mark.parametrize('segment_format', ['sqlite', 'parquet'])
def test_dpi_reconciliation_reads_compact_and_parquet_snapshots(source, tmp_path, segment_format):
    pytest.importorskip('pyarrow')
    output = tmp_path / 'baseline'
    convert(source, output, time_reference='labview-utc')
    snapshot = tmp_path / ('snapshot-' + segment_format)
    Archive.open(output / 'archive').compact(snapshot, segment_format=segment_format)
    result = reconcile(source, output, archive_root=snapshot)
    assert result['passed'], result['errors']
    assert result['records'] == 3 and result['samples'] == 18
