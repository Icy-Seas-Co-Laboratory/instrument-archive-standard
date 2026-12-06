"""Full-resolution background exports do not share the plot point budget."""
import csv
import io
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry.explorer_exports import create_export_router
from test_explorer_queries import BASE, CHANNEL, build


def finish(client, job_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        result = client.get(f"/explorer/archives/test/exports/{job_id}")
        assert result.status_code == 200, result.text
        job = result.json()
        if job["status"] in {"complete", "failed", "cancelled"}:
            return job
        time.sleep(0.01)
    pytest.fail("Export did not finish")


def export_client(archive, tmp_path):
    app = FastAPI()
    app.include_router(create_export_router(lambda _: archive, tmp_path / "cache"))
    return TestClient(app)


def test_regular_export_exceeds_10000_without_changing_grid_or_precision(tmp_path):
    archive, _ = build(tmp_path, count=3)
    with export_client(archive, tmp_path) as client:
        result = client.post("/explorer/archives/test/exports", json={"channels": [CHANNEL],
            "mode": "series", "start": str(BASE), "end": str(BASE + 12001),
            "step_seconds": 1e-9, "max_points": 12})
        assert result.status_code == 202, result.text
        job = finish(client, result.json()["job_id"])
        assert job["status"] == "complete", job
        assert job["processed_points"] == job["total_points"] == 12001
        downloaded = client.get(f"/explorer/archives/test/exports/{job['job_id']}/download")
        assert downloaded.status_code == 200
        assert 'filename="tas-export.csv"' in downloaded.headers["content-disposition"]
        rows = list(csv.DictReader(io.StringIO(downloaded.text)))
        assert len(rows) == 12001
        assert [int(row["timestamp_ns"]) for row in rows] == list(range(BASE, BASE + 12001))
        assert client.get(f"/explorer/archives/another/exports/{job['job_id']}").status_code == 404
    assert not list((tmp_path / "cache").glob("tas-exports-*"))


def test_native_export_preserves_every_duplicate_observation(tmp_path):
    archive, _ = build(tmp_path, count=1005, duplicate=True)
    with export_client(archive, tmp_path) as client:
        response = client.post("/explorer/archives/test/exports", json={"channels": [CHANNEL], "max_points": 12})
        assert response.status_code == 202
        job = finish(client, response.json()["job_id"])
        assert job["status"] == "complete", job
        response = client.get(f"/explorer/archives/test/exports/{job['job_id']}/download")
        rows = list(csv.DictReader(io.StringIO(response.text)))
        assert len(rows) == job["processed_points"] == 1005
        assert {row["timestamp_ns"] for row in rows} == {str(BASE)}
        assert len({(row["segment_uuid"], row["record_id"], row["sample_id"]) for row in rows}) == 1005


def test_export_cancellation_removes_partial_file_and_never_advertises_download(tmp_path, monkeypatch):
    archive, _ = build(tmp_path)
    entered = threading.Event()

    def blocked(*args, cancelled=None, progress=None, **kwargs):
        entered.set()
        while not cancelled():
            time.sleep(0.005)
        yield "channel,timestamp_ns\n"

    monkeypatch.setattr("icyseas_telemetry.explorer_queries._csv_rows", blocked)
    with export_client(archive, tmp_path) as client:
        response = client.post("/explorer/archives/test/exports", json={"channels": [CHANNEL]})
        job_id = response.json()["job_id"]
        assert entered.wait(5)
        assert client.post(f"/explorer/archives/test/exports/{job_id}/cancel").status_code == 200
        job = finish(client, job_id)
        assert job["status"] == "cancelled" and job["download_url"] is None
        assert client.get(f"/explorer/archives/test/exports/{job_id}/download").status_code == 409
        assert not list((tmp_path / "cache").rglob("*.partial"))


def test_changed_archive_during_export_fails_without_a_download(tmp_path, monkeypatch):
    archive, _ = build(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        yield "channel,timestamp_ns\n"

    monkeypatch.setattr("icyseas_telemetry.explorer_queries._csv_rows", blocked)
    with export_client(archive, tmp_path) as client:
        response = client.post("/explorer/archives/test/exports", json={"channels": [CHANNEL]})
        assert entered.wait(5)
        configuration = archive.root / "instruments.toml"
        configuration.write_bytes(configuration.read_bytes() + b"\n")
        release.set()
        job = finish(client, response.json()["job_id"])
        assert job["status"] == "failed" and "changed" in job["error"]
        assert job["download_url"] is None
        assert not list((tmp_path / "cache").rglob("*.csv"))
