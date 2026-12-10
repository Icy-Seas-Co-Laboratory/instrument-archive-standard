"""End-to-end live/archival formats retain payloads, timing and thin QC semantics."""
import json
from pathlib import Path
import re
import shutil

import pytest

from icyseas_ias import Archive, storage
from icyseas_ias.dpi_profile import iter_source_records
from icyseas_ias.dpi_registry import PUBLISHERS, build_configuration
from icyseas_ias.timeutil import format_ns, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1]/'examples/isiis_dpi/instruments.toml'
BASE = parse_ns('2026-01-02T00:00:00Z')


def ctd(event=BASE, count=2000):
    timestamp = format_ns(event) if event is not None else 'invalid-time'
    return f'{timestamp},{count},34,10\n'.encode()


def make_archive(tmp_path, name='live', *, layout='compact', configuration=EXAMPLE):
    return Archive.create(tmp_path/name, configuration, storage_layout=layout)


def test_mixed_parquet_and_live_sqlite_append_restart_and_recompact(tmp_path):
    pytest.importorskip('pyarrow')
    source = make_archive(tmp_path)
    with source.writer() as writer:
        writer.append('ctd.01.csv', ctd(), acquisition_time_ns=BASE)
        writer.seal()
    source_hashes = {p.relative_to(source.root).as_posix(): storage.digest_file(p)
                     for p in storage.segment_paths(source.root)}
    destination = tmp_path/'snapshot'
    source.compact(destination, segment_format='parquet', retention='source-reference')
    archive = Archive.open(destination)
    parquet = storage.segment_paths(archive.root)[0]
    assert parquet.suffix == '.parquet'
    with archive.writer() as writer:
        writer.append('ctd.01.csv', ctd(BASE+1_000_000_000,2100), acquisition_time_ns=BASE+1)
    live = next(p for p in storage.segment_paths(archive.root) if p.suffix == '.sqlite')
    assert int(live.stem) > int(parquet.stem)
    with archive.writer() as writer:
        writer.append('ctd.01.csv', ctd(BASE+2_000_000_000,2200), acquisition_time_ns=BASE+2)
        writer.seal()
    assert [r['acquisition_number'] for r in archive.records('ctd.01.csv')] == [1,2,3]
    assert [r['value'] for r in archive.observations('ctd.01.temperature')] == [15,16,17]
    assert archive.validate()['valid']
    archive.compact(tmp_path/'recompacted', segment_format='parquet', retention='source-reference')
    assert len(Archive.open(tmp_path/'recompacted').observations('ctd.01.temperature')) == 3
    assert source_hashes == {p.relative_to(source.root).as_posix(): storage.digest_file(p)
                            for p in storage.segment_paths(source.root)}


def test_generic_file_ingest_references_original_once_without_dpi_mapping(tmp_path):
    pytest.importorskip('pyarrow')
    source = make_archive(tmp_path)
    original = tmp_path / 'measurements.csv'
    original.write_bytes(b'timestamp,temperature_count,salinity,pressure\n' + ctd() + ctd(BASE+1_000_000_000))
    with source.writer() as writer:
        writer.ingest('ctd.01.csv', original, retain_original=True)
        writer.seal()
    source.compact(tmp_path / 'sealed')
    archive = Archive.open(tmp_path / 'sealed')
    from icyseas_ias.columnar import iter_physical_rows
    rows = list(iter_physical_rows(storage.segment_paths(archive.root)[0]))
    assert all(row['native_payload'] is None for row in rows)
    assert [row['native_payload'] for row in archive.records('ctd.01.csv')] == [ctd(), ctd(BASE+1_000_000_000)]
    assert len(list((archive.root / 'sources').iterdir())) == 1
    assert archive.validate()['valid']


def test_parquet_queries_keep_null_duplicate_out_of_order_and_half_open_semantics(tmp_path):
    pytest.importorskip('pyarrow')
    source = make_archive(tmp_path)
    events = [BASE+2_000_000_000,BASE,BASE,None,BASE+1_000_000_000]
    with source.writer() as writer:
        for i,event in enumerate(events):
            writer.append('ctd.01.csv',ctd(event,2000+i*100),receive_time_ns=BASE+i,
                          acquisition_time_ns=BASE+i)
        writer.seal()
    expected = source.observations('ctd.01.temperature')
    source.compact(tmp_path/'sealed',segment_format='parquet',retention='source-reference',row_group_size=2)
    archive = Archive.open(tmp_path/'sealed')
    assert [(r['acquisition_number'],r['event_time_ns'],r['value']) for r in archive.observations('ctd.01.temperature')] == [
        (r['acquisition_number'],r['event_time_ns'],r['value']) for r in expected]
    assert [r['acquisition_number'] for r in archive.records('ctd.01.csv')] == [4,2,3,5,1]
    assert [r['acquisition_number'] for r in archive.observations('ctd.01.temperature',start=BASE,end=BASE+1_000_000_000)] == [2,3]
    assert [r['acquisition_number'] for r in archive.observations('ctd.01.temperature',limit=1,offset=2)] == [3]
    assert [r['acquisition_number'] for r in archive.observations('ctd.01.temperature',start=BASE+3,end=BASE+5,time_basis='receive')] == [4,5]
    assert archive.latest('ctd.01.temperature',as_of=BASE)['value'] == 17
    assert archive.at(BASE, ['ctd.01.temperature'])[0]['value'] == 17
    assert archive.at(BASE+500_000_000,['ctd.01.temperature'])[0]['value'] == 18
    series = archive.series(BASE,BASE+1_000_000_000,step_seconds=0.5,channels=['ctd.01.temperature'])
    assert [row['values'][0]['value'] for row in series] == [17,18]


def test_reference_payload_slices_handle_headers_blanks_and_multiline_csv(tmp_path):
    pytest.importorskip('pyarrow')
    config = tmp_path/'publisher.toml'
    config.write_text(build_configuration(labview_utc_offset_seconds=0,publisher_directories=['CTD 1 Publisher']))
    source = make_archive(tmp_path,configuration=config)
    original = tmp_path/'publisher.csv'
    header = PUBLISHERS['CTD 1 Publisher'].header.encode()+b'\r\n'
    multiline = b'3741293410.00000000,"12\r\n.5",1,2,3,4,5\r\n'
    ordinary = b'3741293411.00000000,13,1,2,3,4,5\r\n'
    original.write_bytes(header+b'\r\n'+multiline+b'\r\n'+ordinary)
    checksum = storage.digest_file(original)
    retained = f'sources/{checksum}-publisher.csv'
    shutil.copyfile(original,source.root/retained)
    expected = []
    with source.writer() as writer:
        for item in iter_source_records(original):
            if item.kind in ('blank','header'):
                continue
            expected.append(item.raw_bytes)
            writer.append('ctd.01.samples',item.raw_bytes,provenance={
                'source_name':original.name,'sha256':checksum,'ordinal':item.line_number,'retained_path':retained})
        writer.seal()
    source.compact(tmp_path/'referenced',segment_format='parquet',retention='source-reference',physical_line_ordinals=True)
    archive = Archive.open(tmp_path/'referenced')
    parquet = storage.segment_paths(archive.root)[0]
    from icyseas_ias.columnar import iter_physical_rows
    physical = list(iter_physical_rows(parquet))
    assert all(row['native_payload'] is None for row in physical)
    assert [row['source_byte_length'] for row in physical] == [len(value) for value in expected]
    assert storage.digest_file(original) == checksum
    original.unlink()
    shutil.rmtree(source.root)
    assert [row['native_payload'] for row in archive.records('ctd.01.samples')] == expected
    assert archive.observations('ctd.01.temperature')[0]['qc'] == 9
    assert archive.validate()['valid']


def test_compact_stateless_missing_and_bounds_match_legacy_without_temporal_tests(tmp_path):
    configuration = tmp_path/'sample_only.toml'
    text = re.sub(r'\[instruments\.streams\.channels\.qc\.rate_of_change\]\n.*?(?=\[instruments\.streams\.channels\.interpolation\])',
                  '',EXAMPLE.read_text(),flags=re.DOTALL)
    configuration.write_text(text)
    archives = [make_archive(tmp_path,name,layout=layout,configuration=configuration)
                for name,layout in [('legacy','legacy'),('compact','compact')]]
    for archive in archives:
        with archive.writer() as writer:
            for i,count in enumerate((2000,'NA',10000,2100)):
                writer.append('ctd.01.csv',ctd(BASE+i*1_000_000_000,count))
            writer.seal()
    def scientific_rows(archive):
        return [(row['event_time_ns'],row['value'],row['native_value'],row['qc'],row['qc_results'],row['calibration_revision'])
                for row in archive.observations('ctd.01.temperature')]
    assert scientific_rows(archives[0]) == scientific_rows(archives[1])
    assert [row['qc'] for row in archives[1].observations('ctd.01.temperature')] == [1,9,4,1]


def test_inline_snapshot_keeps_native_bytes_and_clears_unretained_storage_pointers(tmp_path):
    source = make_archive(tmp_path)
    original = tmp_path/'historical.csv'
    original.write_bytes(b'timestamp,temperature_count,salinity,pressure\n'+ctd())
    with source.writer() as writer:
        writer.ingest('ctd.01.csv',original,retain_original=True)
        writer.seal()
    source.compact(tmp_path/'inline',segment_format='sqlite',retention='inline')
    archive = Archive.open(tmp_path/'inline')
    record = archive.records('ctd.01.csv')[0]
    assert record['native_payload'] == ctd()
    assert record['source_provenance']['retained_path'] is None
    assert record['source_provenance']['sha256'] == storage.digest_file(original)
    assert list((archive.root/'sources').iterdir()) == []
    assert archive.validate()['valid']


def test_reference_snapshot_can_be_reexported_as_independent_inline_payloads(tmp_path):
    source = make_archive(tmp_path)
    original = tmp_path/'historical.csv'
    original.write_bytes(b'timestamp,temperature_count,salinity,pressure\n'+ctd())
    with source.writer() as writer:
        writer.ingest('ctd.01.csv',original,retain_original=True)
        writer.seal()
    source.compact(tmp_path/'referenced',segment_format='sqlite',retention='source-reference',physical_line_ordinals=True)
    referenced = Archive.open(tmp_path/'referenced')
    referenced.compact(tmp_path/'inline',segment_format='sqlite',retention='inline')
    archive = Archive.open(tmp_path/'inline')
    shutil.rmtree(source.root)
    shutil.rmtree(referenced.root)
    original.unlink()
    assert archive.records('ctd.01.csv')[0]['native_payload'] == ctd()
    assert archive.records('ctd.01.csv')[0]['source_provenance']['retained_path'] is None
    assert archive.validate()['valid']


def test_parquet_missing_sidecar_and_catalog_are_recovered_without_changing_data(tmp_path):
    pytest.importorskip('pyarrow')
    source = make_archive(tmp_path)
    with source.writer() as writer:
        writer.append('ctd.01.csv',ctd())
        writer.seal()
    source.compact(tmp_path/'snapshot',segment_format='parquet',retention='source-reference')
    archive = Archive.open(tmp_path/'snapshot')
    parquet = storage.segment_paths(archive.root)[0]
    checksum = storage.digest_file(parquet)
    Path(str(parquet)+'.sha256').unlink()
    (archive.root/'catalog.sqlite').unlink()
    with archive.writer():
        pass
    assert storage.digest_file(parquet) == checksum
    assert Path(str(parquet)+'.sha256').read_text().strip() == checksum
    assert archive.validate()['valid']


def test_failed_parquet_verification_does_not_publish_or_change_source(tmp_path,monkeypatch):
    pytest.importorskip('pyarrow')
    from icyseas_ias import columnar
    source = make_archive(tmp_path)
    with source.writer() as writer:
        writer.append('ctd.01.csv',ctd())
        writer.seal()
    segment = storage.segment_paths(source.root)[0]
    checksum = storage.digest_file(segment)
    destination = tmp_path/'rejected.parquet'
    monkeypatch.setattr(columnar,'_digest',lambda rows:(-1,'wrong digest'))
    with pytest.raises(ValueError,match='round-trip verification'):
        columnar.seal_parquet(segment,destination)
    assert not destination.exists()
    assert not destination.with_name(destination.name+'.pending').exists()
    assert storage.digest_file(segment) == checksum


@pytest.mark.parametrize("layout", ["legacy", "compact", "parquet"])
def test_record_inputs_join_exact_identity_across_duplicate_timestamps(tmp_path, layout):
    archive = make_archive(tmp_path, layout="legacy" if layout == "legacy" else "compact")
    with archive.writer() as writer:
        for i in range(4):
            writer.append("ctd.01.csv", ctd(BASE, 2000 + i), acquisition_time_ns=BASE + i)
            if i == 1:
                writer.seal()
        writer.seal()
    if layout == "parquet":
        pytest.importorskip("pyarrow")
        archive.compact(tmp_path / "sealed", segment_format="parquet", row_group_size=2)
        archive = Archive.open(tmp_path / "sealed")
    temperature = "ctd.01.temperature"
    salinity = "ctd.01.salinity"
    with storage.ObservationReader(archive.root) as reader:
        anchors = reader.read(salinity)
        expected = reader.read(temperature)
        assert len({row["segment_uuid"] for row in anchors}) == 2
        for anchor, temp in zip(anchors, expected, strict=True):
            actual = reader.record_inputs(anchor, [temperature, salinity, "absent"])
            assert actual == {temperature: temp, salinity: anchor}
        assert [row["native_value"] for row in expected] == [2000, 2001, 2002, 2003]
