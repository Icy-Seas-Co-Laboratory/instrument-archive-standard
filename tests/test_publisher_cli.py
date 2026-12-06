"""Installed CLI paths expose complete publisher preservation and failure states."""
import json
from pathlib import Path

import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.cli import main
from icyseas_telemetry.dpi_registry import PUBLISHERS
from icyseas_telemetry.timeutil import labview_ns


@pytest.fixture
def publisher_source(tmp_path):
    source = tmp_path / "cruise" / "publishers"
    publisher = source / "CTD 1 Publisher"
    publisher.mkdir(parents=True)
    first = b"3740446904.66475105,12,34,10,9,33,1450\r\n"
    (publisher / "001.csv").write_bytes(PUBLISHERS[publisher.name].header.encode() + b"\r\n" + first)
    (publisher / "002.csv").write_bytes(b"\r\n" + first.replace(b".66475105", b".66475106"))
    logger = source / "Basler Camera"
    logger.mkdir()
    (logger / "camera.csv").write_bytes(b'*** START LOGGER ***{"status":true,"source":"error"}')
    return source


def test_preflight_build_status_and_complete_resume_preserve_clock(publisher_source, tmp_path, capsys):
    report = tmp_path / "preflight.json"
    assert main(["publishers", "preflight", str(publisher_source), "--time-reference", "labview-system",
                 "--output", str(report)]) == 0
    preflight = json.loads(capsys.readouterr().out)
    assert preflight["ready"] and preflight["totals"]["records"] == 2
    assert preflight["totals"]["ancillary_files"] == 1
    output = tmp_path / "assessment"
    assert main(["publishers", "build", str(publisher_source), "--output", str(output),
                 "--preflight", str(report), "--batch-size", "1"]) == 0
    built = json.loads(capsys.readouterr().out)
    assert built["status"] == "complete" and built["records"] == 2
    archive = Archive.open(output / "archive")
    rows = archive.records()
    assert rows[0]["source_timestamp"] == "3740446904.66475105"
    assert rows[0]["event_time_ns"] == labview_ns(rows[0]["source_timestamp"])
    assert rows[1]["event_time_ns"] - rows[0]["event_time_ns"] == 10
    sealed = {str(path): path.read_bytes() for path in archive.root.glob("streams/*/*.sqlite")}
    assert main(["publishers", "build", str(publisher_source), "--output", str(output), "--resume"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "complete"
    assert main(["publishers", "status", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "complete"
    assert all(Path(path).read_bytes() == data for path, data in sealed.items())
    assert main(["publishers", "reconcile", str(publisher_source), str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["passed"]


def test_cli_reconciliation_can_verify_separate_parquet_snapshot(publisher_source, tmp_path, capsys):
    pytest.importorskip("pyarrow")
    output = tmp_path / "assessment"
    assert main(["publishers", "build", str(publisher_source), "--output", str(output),
                 "--time-reference", "labview-system"]) == 0
    capsys.readouterr()
    snapshot = tmp_path / "snapshot"
    Archive.open(output / "archive").compact(snapshot, physical_line_ordinals=True)
    assert main(["publishers", "reconcile", str(publisher_source), str(output), "--archive", str(snapshot)]) == 0
    assert json.loads(capsys.readouterr().out)["passed"]


def test_blocked_preflight_and_changed_source_have_failure_exit_codes(publisher_source, tmp_path, capsys):
    unknown = publisher_source / "Unknown Publisher"
    unknown.mkdir()
    (unknown / "data.csv").write_text("Time,x\n3740446904.66475105,42\n")
    assert main(["publishers", "preflight", str(publisher_source)]) == 1
    blocked = json.loads(capsys.readouterr().out)
    assert not blocked["ready"] and blocked["errors"]
    report = tmp_path / "retained.json"
    assert main(["publishers", "preflight", str(publisher_source), "--retain-only", "Unknown Publisher/data.csv",
                 "--output", str(report)]) == 0
    capsys.readouterr()
    source_file = publisher_source / "CTD 1 Publisher/001.csv"
    source_file.write_bytes(source_file.read_bytes() + b"3740446905.66475105,12,34,10,9,33,1450\n")
    assert main(["publishers", "build", str(publisher_source), "--output", str(tmp_path / "changed"),
                 "--preflight", str(report)]) == 1
    assert "changed" in capsys.readouterr().err.lower()
    assert not (tmp_path / "changed/archive").exists()


def test_quoted_home_source_cannot_write_report_inside_originals(publisher_source, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    output = publisher_source / "report.json"
    before = {path: path.read_bytes() for path in publisher_source.rglob("*") if path.is_file()}
    assert main(["publishers", "preflight", "~/cruise/publishers", "--output", str(output)]) == 1
    assert "outside" in capsys.readouterr().err
    assert not output.exists()
    assert {path: path.read_bytes() for path in before} == before


def test_publisher_cli_preserves_source_symlink_rejection(publisher_source, tmp_path, capsys):
    alias = tmp_path / "source-alias"
    alias.symlink_to(publisher_source, target_is_directory=True)
    assert main(["publishers", "preflight", str(alias)]) == 1
    assert "symlink" in capsys.readouterr().err.lower()
