"""Read-side integration tests and policy edge cases with deterministic values."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry.api import create_app
from icyseas_telemetry.interpolation import evaluate
from icyseas_telemetry.query import QueryService
from icyseas_telemetry.storage import SCHEMA, encode_value, rebuild_index
from icyseas_telemetry.timeutil import format_ns


CONFIG = '''[archive]
deployment_uuid = "00000000-0000-0000-0000-000000000001"
deployment_name = "Query integration"
platform_name = "test"
[[instruments]]
key = "test.01"
device_uuid = "00000000-0000-0000-0000-000000000002"
installation_uuid = "00000000-0000-0000-0000-000000000003"
manufacturer = "Synthetic"
model = "Test"
role = "test"
[[instruments.streams]]
key = "test.01.data"
uuid = "00000000-0000-0000-0000-000000000004"
clock_id = "test"
timestamp_basis = "device"
[instruments.streams.parser]
type = "jsonl"
types = { temperature = "float64", heading = "float64" }
[[instruments.streams.channels]]
key = "test.01.temperature"
input_field = "temperature"
value_type = "float64"
units = "degree_Celsius"
[instruments.streams.channels.interpolation]
method = "linear"
max_gap_seconds = 15
max_age_seconds = 5
[[instruments.streams.channels]]
key = "test.01.heading"
input_field = "heading"
value_type = "float64"
units = "degree"
[instruments.streams.channels.interpolation]
method = "circular_linear"
max_gap_seconds = 15
max_age_seconds = 5
'''


@pytest.fixture
def archive_path(tmp_path: Path) -> Path:
    root = tmp_path / "deployment"
    root.mkdir()
    data = CONFIG.encode()
    digest = hashlib.sha256(data).hexdigest()
    (root / "instruments.toml").write_bytes(data)
    (root / "revisions").mkdir()
    (root / "revisions" / f"{digest}.toml").write_bytes(data)
    path = root / "streams" / "test.01.data" / "000001.sqlite"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO segment_meta VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            "00000000-0000-0000-0000-000000000005", "test.01.data",
            "00000000-0000-0000-0000-000000000004", "test.01",
            "00000000-0000-0000-0000-000000000002", "00000000-0000-0000-0000-000000000003",
            digest, 0, 0, 0, "0.1.0"))
        sample_id = 0
        for record_id, instant in enumerate((0, 10_000_000_000, 20_000_000_000), 1):
            db.execute("INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                record_id, record_id, instant, instant, instant + 100,
                json.dumps(format_ns(instant)), None, "test", "device", None,
                bytes(range(256)), "binary", json.dumps({"ordinal": record_id}), "valid", "[]"))
            for channel, value in (("temperature", float((record_id - 1) * 10)),
                                   ("heading", [359.0, 1.0, 3.0][record_id - 1])):
                sample_id += 1
                flag = 4 if channel == "temperature" and record_id == 2 else 1
                encoded = encode_value(value, "float64")
                db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    sample_id, record_id, f"test.01.{channel}", instant,
                    *encoded, *encoded, flag, "evaluated", None, "0.1.0"))
                db.execute("INSERT INTO qc_results VALUES (?,?,?,?)", (sample_id, "gross_range", flag, None))
    rebuild_index(root)
    return root


def row(instant: int, value: object, qc: int = 1, digest: str = "a") -> dict:
    return {"event_time_ns": instant * 1_000_000_000, "value": value,
            "qc": qc, "config_digest": digest, "units": "1"}


def run(method: str, instant: int, before: dict | None, after: dict | None, **policy: object) -> dict:
    return evaluate("test", instant * 1_000_000_000, {"method": method, **policy}, before, after, units="1")


def test_linear_and_circular_methods():
    linear = run("linear", 5, row(0, 2), row(10, 12), max_gap_seconds=10)
    assert linear["value"] == 7
    assert linear["status"] == "interpolated"
    assert run("circular_linear", 5, row(0, 359), row(10, 1), max_gap_seconds=10)["value"] == 0
    assert run("linear", 5, row(0, 2), row(10, 12), max_gap_seconds=9)["reason"] == "maximum_gap_exceeded"
    assert run("linear", 5, None, row(10, 12))["reason"] == "not_bracketed"
    assert run("linear", 5, row(0, [1]), row(10, [2]))["reason"] == "scalar_numeric_values_required"
    assert run("linear", 5, row(0, 1e308), row(10, -1e308))["value"] == 0
    assert run("circular_linear", 5, row(0, 1e308), row(10, -1e308))["usable"]


def test_exact_qc_rejection_and_missing_are_explicit():
    exact = run("linear", 0, row(0, 999, 4), row(10, 10))
    assert exact["value"] == 999
    assert exact["qc"] == 4
    assert exact["status"] == "observed"
    assert exact["usable"] is False
    assert exact["reason"] == "qc_rejected"
    assert run("linear", 5, row(0, 0), row(10, 99, 4))["reason"] == "qc_rejected"
    assert run("none", 5, row(0, 0), row(10, 1))["reason"] == "no_exact_observation"
    assert run("none", 0, row(0, None, 9), None)["reason"] == "missing_value"


def test_selection_limits_and_revision_boundary():
    assert run("nearest", 5, row(0, 1), row(10, 2), max_distance_seconds=5)["value"] == 1
    assert run("nearest", 5, row(0, 1), row(10, 2), max_distance_seconds=4)["reason"] == "maximum_distance_exceeded"
    assert run("nearest", 5, row(0, 1, 4), row(10, 2), max_distance_seconds=5)["reason"] == "qc_rejected"
    assert run("previous", 5, row(0, [1, 2]), row(10, [3, 4]), max_age_seconds=5)["value"] == [1, 2]
    assert run("previous", 5, row(0, 1), row(10, 2), max_age_seconds=4)["reason"] == "maximum_age_exceeded"
    assert run("linear", 5, row(0, 1, digest="a"), row(10, 2, digest="b"))["reason"] == "configuration_revision_boundary"
    assert run("nearest", 5, row(0, 1, digest="a"), row(10, 2, digest="b"), max_distance_seconds=5)["reason"] == "configuration_revision_boundary"
    assert run("previous", 5, row(0, 1, digest="a"), row(10, 2, digest="b"), max_age_seconds=5)["value"] == 1


def test_query_scientific_semantics(archive_path: Path):
    archive = QueryService.open(archive_path)
    assert len(archive.instruments()) == 1
    assert len(archive.channels()) == 2
    assert len(archive.observations("test.01.temperature", start=0, end=10_000_000_000)) == 1
    assert archive.at(5_000_000_000, ["test.01.heading"])[0]["value"] == 0
    # The immediate rejected observation blocks interpolation; it is never skipped.
    assert archive.at(5_000_000_000, ["test.01.temperature"])[0]["reason"] == "qc_rejected"
    assert archive.latest("test.01.temperature", 10_000_000_000)["qc"] == 4
    assert archive.latest("test.01.heading", 26_000_000_000)["status"] == "stale"
    assert archive.latest("test.01.heading", -1)["reason"] == "no_preceding_observation"
    assert len(archive.observations("test.01.heading", start=0, end=100, time_basis="receive")) == 0
    assert archive.records()[0]["native_payload"] == bytes(range(256))


def test_api_matches_python_and_has_validated_openapi(archive_path: Path):
    archive = QueryService.open(archive_path)
    client = TestClient(create_app(archive_path))
    assert client.get("/v1/archive").status_code == 200
    assert len(client.get("/v1/channels").json()) == 2
    instant = format_ns(5_000_000_000)
    params = [("timestamp", instant), ("channels", "test.01.heading"), ("channels", "test.01.temperature")]
    synchronized = client.get("/v1/at", params=params)
    assert synchronized.status_code == 200
    assert synchronized.json() == archive.at(instant, ["test.01.heading", "test.01.temperature"])
    latest = client.get("/v1/channels/test.01.heading/latest", params={"as_of": instant})
    assert latest.json() == archive.latest("test.01.heading", instant)
    observations = client.get("/v1/observations", params={"channel": "test.01.heading"})
    assert observations.status_code == 200
    assert observations.json() == archive.observations("test.01.heading")
    records = client.get("/v1/records")
    assert records.status_code == 200
    assert base64.b64decode(records.json()[0]["native_payload"]) == bytes(range(256))
    assert records.json()[0]["native_payload_encoding"] == "base64"
    schema = client.get("/openapi.json").json()
    assert len([path for path in schema["paths"] if path.startswith("/v1/")]) == 7


def test_series_grid_and_request_limits(archive_path: Path):
    archive = QueryService.open(archive_path)
    grid = archive.series(0, 10_000_000_000, step_seconds=2, channels=["test.01.heading"])
    assert [point["timestamp_ns"] for point in grid] == [0, 2_000_000_000, 4_000_000_000, 6_000_000_000, 8_000_000_000]
    client = TestClient(create_app(archive_path))
    params = {"start": format_ns(0), "end": format_ns(10_000_000_000), "step_seconds": 2, "channels": "test.01.heading"}
    assert client.get("/v1/series", params=params).json() == grid
    with pytest.raises(ValueError, match="exceeds"):
        archive.series(0, 10_001_000_000_000, channels=["test.01.heading"])
    with pytest.raises(ValueError, match="nanoseconds"):
        archive.series(0, 10, step_seconds=0.0000000001)
    assert client.get("/v1/records", params={"limit": 10001}).status_code == 422
    assert client.get("/v1/observations", params={"channel": "test.01.heading", "limit": 0}).status_code == 422
    assert client.get("/v1/at", params={"timestamp": "2026-01-01T00:00:00"}).status_code == 422
    assert client.get("/v1/at", params={"timestamp": "bad"}).status_code == 422
    assert client.get("/v1/at", params={"timestamp": format_ns(0), "channels": "unknown"}).status_code == 404
    assert client.get("/v1/series", params={"start": format_ns(1), "end": format_ns(0)}).status_code == 422


def test_catalog_loss_and_copied_archive_are_readable(archive_path: Path, tmp_path: Path):
    import shutil
    destination = tmp_path / "copied"
    shutil.copytree(archive_path, destination)
    (destination / "catalog.sqlite").unlink()
    archive = QueryService.open(destination)
    assert archive.at(5_000_000_000, ["test.01.heading"])[0]["value"] == 0


def test_duplicate_out_of_order_records_choose_last_acquisition(archive_path: Path):
    path = archive_path / "streams" / "test.01.data" / "000001.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("""INSERT INTO records SELECT 4,4,30000000000,event_time_ns,receive_time_ns,
                   source_timestamp,source_sequence,clock_id,timestamp_basis,timestamp_uncertainty_ns,
                   native_payload,payload_encoding,source_provenance,parsing_status,diagnostics
                   FROM records WHERE record_id=2""")
        encoded = encode_value(3.0, "float64")
        db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            7, 4, "test.01.heading", 10_000_000_000, *encoded, *encoded, 1, "evaluated", None, "0.1.0"))
    archive = QueryService.open(archive_path)
    assert [sample["record_id"] for sample in archive.observations("test.01.heading")] == [1, 2, 4, 3]
    assert archive.at(10_000_000_000, ["test.01.heading"])[0]["value"] == 3
    # Future duplicate endpoints use the same latest-acquired observation.
    assert archive.at(5_000_000_000, ["test.01.heading"])[0]["value"] == 1


def test_revision_checksum_and_archive_path_safety(archive_path: Path, tmp_path: Path):
    snapshot = next((archive_path / "revisions").glob("*.toml"))
    snapshot.write_bytes(snapshot.read_bytes() + b"\n# tampered\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        QueryService.open(archive_path).channels()
    other = tmp_path / "external.toml"
    other.write_text(CONFIG)
    active = archive_path / "instruments.toml"
    active.unlink()
    active.symlink_to(other)
    with pytest.raises(ValueError, match="escapes archive"):
        QueryService.open(archive_path)


def test_nanosecond_grid_and_signed_timestamp_boundaries(archive_path: Path):
    archive = QueryService.open(archive_path)
    grid = archive.series(0, 3, step_seconds=0.000000001, channels=["test.01.heading"])
    assert [point["timestamp_ns"] for point in grid] == [0, 1, 2]
    assert archive.latest("test.01.heading", 2**63 - 1)["status"] == "stale"
    assert archive.latest("test.01.heading", -(2**63))["reason"] == "no_preceding_observation"
