"""Acceptance smoke tests exercise installed entry points outside the source tree."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import shutil
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.api import create_app
from icyseas_telemetry.cli import main, parser
from icyseas_telemetry.timeutil import parse_ns


def run_cli(directory: Path, *arguments: str) -> object:
    result = subprocess.run([sys.executable, "-m", "icyseas_telemetry", *map(str, arguments)],
                            cwd=directory, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def demonstration(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("installed-cli")
    root = directory / "demo"
    result = run_cli(directory, "demo", "--output", str(root))
    assert result["validation"]["valid"]
    return root


def test_all_read_commands_and_portable_sealed_copy(demonstration: Path):
    directory = demonstration.parent
    validation = run_cli(directory, "validate", str(demonstration))
    assert validation["valid"]
    assert validation["segments"] == 7
    inspection = run_cli(directory, "inspect", str(demonstration))
    assert len(inspection["instruments"]) == 7
    assert all(segment["sealed"] for segment in inspection["segments"])
    assert all(segment["checksum"] for segment in inspection["segments"])
    assert len(run_cli(directory, "channels", str(demonstration))) >= 20
    values = run_cli(directory, "query", str(demonstration), "--channel", "ctd.01.temperature",
                     "--start", "2026-01-02T00:00:00Z", "--end", "2026-01-02T00:01:00Z")
    assert len(values) == 210
    assert any(value["qc"] == 4 for value in values)
    assert any(value["value"] is None for value in values)
    second = run_cli(directory, "query", str(demonstration), "--channel", "ctd.02.temperature", "--limit", "1")
    assert second[0]["calibration_revision"] and values[0]["calibration_revision"]
    calibrations = {channel["key"]: channel["calibration"] for channel in inspection["channels"]}
    assert calibrations["ctd.01.temperature"]["device_uuid"] != calibrations["ctd.02.temperature"]["device_uuid"]
    assert calibrations["ctd.01.temperature"]["coefficients"] != calibrations["ctd.02.temperature"]["coefficients"]
    assert second[0]["value"] != values[0]["value"]
    copied = directory / "portable-copy"
    shutil.copytree(demonstration, copied)
    (copied / "catalog.sqlite").unlink()
    reopened = Archive.open(copied)
    assert reopened.validate()["valid"]
    assert reopened.observations("ctd.01.temperature") == values
    assert run_cli(directory, "rebuild-index", str(copied))["segments_indexed"] == 7
    assert run_cli(directory, "validate", str(copied))["valid"]
    assert not list(copied.glob("streams/*/*-wal"))


def test_real_demo_http_endpoints_and_binary_source_bytes(demonstration: Path):
    archive = Archive.open(demonstration)
    client = TestClient(create_app(demonstration))
    assert client.get("/v1/archive").status_code == 200
    assert client.get("/v1/channels").status_code == 200
    start = "2026-01-02T00:00:00Z"
    instant = "2026-01-02T00:00:00.100000000Z"
    latest = client.get("/v1/channels/ctd.01.temperature/latest", params={"as_of": start})
    assert latest.status_code == 200
    assert latest.json() == archive.latest("ctd.01.temperature", start)
    rows = client.get("/v1/observations", params={"channel": "ctd.01.temperature"})
    assert rows.status_code == 200
    assert rows.json() == archive.observations("ctd.01.temperature")
    synchronized = client.get("/v1/at", params=[("timestamp", instant), ("channels", "flight.01.heading"),
                                                ("channels", "ctd.01.temperature")])
    assert synchronized.status_code == 200
    assert synchronized.json()[0]["value"] == 0
    assert synchronized.json() == archive.at(instant, ["flight.01.heading", "ctd.01.temperature"])
    parameters = {"start": start, "end": "2026-01-02T00:00:01Z", "step_seconds": 0.2, "channels": "flight.01.heading"}
    series = client.get("/v1/series", params=parameters)
    assert series.status_code == 200
    assert len(series.json()) == 5
    assert series.json() == archive.series(start, parameters["end"], 0.2, ["flight.01.heading"])
    binary = client.get("/v1/records", params={"stream": "acs.01.binary", "limit": 1})
    assert binary.status_code == 200
    source_record = archive.records("acs.01.binary", limit=1)[0]
    retained = demonstration / source_record["source_provenance"]["retained_path"]
    payload = base64.b64decode(binary.json()[0]["native_payload"])
    assert payload == source_record["native_payload"] == retained.read_bytes()[:256]
    assert len(payload) == 256
    navigation = archive.records("gps.01.nmea")
    assert any(record["event_time_ns"] is None for record in navigation)
    assert any(record["parsing_status"] == "invalid" for record in navigation)
    assert any(record["event_time_ns"] == parse_ns(start) for record in navigation)


def test_write_cli_commands_use_shared_pipeline(demonstration: Path, tmp_path: Path):
    target = tmp_path / "fresh"
    run_cli(tmp_path, "init", str(target), "--config", str(demonstration / "instruments.toml"))
    source = tmp_path / "events.jsonl"
    message = {"timestamp": "2026-01-02T00:00:00.000000001Z", "event": {"message": "shared semantics", "level": "info"}}
    source.write_text(json.dumps(message) + "\n")
    imported = run_cli(tmp_path, "ingest", str(target), str(source), "--stream", "system.01.jsonl", "--retain-original")
    assert imported["records"] == 1
    envelopes = tmp_path / "envelopes.jsonl"
    envelopes.write_text(json.dumps({"stream": "system.01.jsonl", "payload": json.dumps(message),
                                     "receive_time_ns": "2026-01-02T00:00:01Z"}) + "\n")
    assert run_cli(tmp_path, "append", str(target), "--input", str(envelopes))["appended"] == 1
    assert run_cli(tmp_path, "seal", str(target))["sealed"]
    records = Archive.open(target).records("system.01.jsonl")
    assert len(records) == 2
    assert records[0]["event_time_ns"] == records[1]["event_time_ns"] == parse_ns(message["timestamp"])
    assert records[0]["receive_time_ns"] is None
    assert records[1]["receive_time_ns"] == parse_ns("2026-01-02T00:00:01Z")
    assert run_cli(tmp_path, "validate", str(target))["valid"]


def test_serve_uses_localhost_and_read_only_app(demonstration: Path, monkeypatch: pytest.MonkeyPatch):
    assert parser().parse_args(["serve", str(demonstration)]).host == "127.0.0.1"
    captured = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: captured.update(app=app, **options))
    assert main(["serve", str(demonstration)]) == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8008
    assert TestClient(captured["app"]).get("/v1/archive").status_code == 200
