"""Bounded acceptance checks use source-derived CSV fixtures and real TAS APIs."""
import json
from pathlib import Path

import pytest

from icyseas_telemetry.archive import Archive
from icyseas_telemetry.dpi_checks import run_checks, verify_copy
from icyseas_telemetry.dpi_convert import convert
from icyseas_telemetry.dpi_registry import PUBLISHERS
from icyseas_telemetry.timeutil import labview_ns


@pytest.fixture
def converted(tmp_path):
    source = tmp_path / "source"
    ctd = source / "CTD 1 Publisher"
    ctd.mkdir(parents=True)
    first = (b"3741293410.40489101,12.4745000000000008,0.24257999999999999,-0.214,"
             b"-0.212527038,1.67700000000000005,1458.85699999999997\r\n")
    # A later timestamp lets checks discover the actual latest time instead of
    # querying current wall time or assuming the deployment's filename date.
    last = first.replace(b"3741293410.40489101", b"3741293412.40489101").replace(b"12.4745000000000008", b"13.5")
    (ctd / "001.csv").write_bytes(PUBLISHERS[ctd.name].header.encode() + b"\r\n" + first + first)
    (ctd / "002.csv").write_bytes(b"\r\n" + last)
    gps = source / "GPS Publisher"
    gps.mkdir()
    (gps / "001.csv").write_bytes(PUBLISHERS[gps.name].header.encode() + b"\r\n" +
        b"3741300434.105721,GPGGA,020718.47,5747.40990099999998,N,14729.7420770000008,W,"
        b"2,9,0.90000000000000002,1.39999999999999991,M,7.92999999999999971,M,1.2,seconds,0001,6\r\n")
    output = tmp_path / "assessment"
    convert(source, output, time_reference="labview-utc", batch_size=2)
    return output / "archive", tmp_path / "checks"


def test_query_checks_use_real_coverage_values_and_seven_routes(converted):
    archive, output = converted
    result = run_checks(archive, output)
    assert result["passed"], result["errors"]
    ctd = result["streams"]["ctd.01.samples"]
    assert ctd["first"]["value"] == 12.4745
    assert ctd["last"]["value"] == 13.5
    assert ctd["last"]["event_time_ns"] == labview_ns("3741293412.40489101")
    assert ctd["half_open_boundary_passed"]
    synchronized = result["synchronized"]["values"]
    assert synchronized[0]["status"] == "observed"
    assert synchronized[-1]["channel"] == "gps.01.message_type"
    assert synchronized[-1]["reason"] == "no_exact_observation"
    assert result["series_1_hz"]["unavailable_points"] == 3
    assert len(result["http"]) == 7
    assert all(route["status_code"] == 200 for route in result["http"].values())
    assert json.loads((output / "query_checks.json").read_text()) == result


@pytest.mark.parametrize('segment_format', ['sqlite', 'parquet'])
def test_source_backed_acceptance_checks_support_compact_formats(converted, segment_format):
    if segment_format == 'parquet':
        pytest.importorskip('pyarrow')
    archive, output = converted
    destination = output.parent / 'compact'
    Archive.open(archive).compact(destination, segment_format=segment_format, physical_line_ordinals=True)
    result = run_checks(destination, output)
    assert result['passed'], result['errors']
    assert len(result['http']) == 7


def test_independent_copy_reopens_without_original_and_rebuilds_catalog(converted):
    archive, output = converted
    result = verify_copy(archive, output)
    assert result["passed"], result["errors"]
    assert result["original_unavailable_during_checks"] and result["original_restored"]
    assert result["rebuilt_segments"] == 2
    assert archive.is_dir()
    assert not list(archive.parent.glob("archive.portability-*"))
    assert json.loads((output / "copy_checks.json").read_text()) == result


def test_copy_failure_restores_original(converted, monkeypatch):
    archive, output = converted
    monkeypatch.setattr(Archive, "validate", lambda self: {"valid": False, "errors": ["test rejection"]})
    result = verify_copy(archive, output)
    assert not result["passed"]
    assert "test rejection" in result["errors"][0]
    assert result["original_restored"] and archive.is_dir()
    assert not list(archive.parent.glob("archive.portability-*"))
