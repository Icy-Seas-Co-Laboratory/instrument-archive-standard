"""Read-only scale checks against an existing archive; output stays external.

Example: .venv/bin/python scripts/verify_explorer_scale.py ARCHIVE --output .tas-explorer/scale
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import resource
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from icyseas_telemetry import Archive
from icyseas_telemetry.explorer_exports import create_export_router
from icyseas_telemetry.explorer_queries import create_science_router, _metadata_fingerprint


def await_job(client, url, *, terminal="completed", timeout=1800):
    deadline = time.monotonic() + timeout
    last = -1
    while time.monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        job = response.json()
        if job.get("processed_points", 0) // 100000 != last:
            last = job.get("processed_points", 0) // 100000
            print(job["status"], job.get("processed_points", 0), flush=True)
        if job["status"] not in {"queued", "running"}:
            assert job["status"] == terminal, job
            return job
        time.sleep(.1)
    raise TimeoutError("Scale check timed out")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--channel", default="ctd.01.temperature")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root, output = args.archive.resolve(), args.output.resolve()
    if output == root or output.is_relative_to(root):
        raise ValueError("Put scale-check output outside the archive")
    output.mkdir(parents=True, exist_ok=True)
    archive = Archive.open(root)
    before = _metadata_fingerprint(archive)
    app = FastAPI()
    app.include_router(create_science_router(lambda _: archive, cache_root=output / "cache"))
    app.include_router(create_export_router(lambda _: archive, output / "exports"))
    base = "/explorer/archives/scale"
    metrics = {"archive": str(root), "channel": args.channel}
    with TestClient(app) as client:
        started = time.monotonic()
        metadata = client.get(base + "/metadata").json()
        coverage = metadata["coverage"][args.channel]
        metrics["metadata_seconds"] = time.monotonic() - started
        request = {"channels": [args.channel], "mode": "native", "start": coverage["start_ns"],
                   "end": coverage["end_ns"], "max_points": 1800}

        def plot(request):
            started = time.monotonic()
            response = client.post(base + "/query/start", json=request)
            assert response.status_code == 202, response.text
            job = await_job(client, base + "/query/jobs/" + response.json()["job_id"])
            return job["result"]["series"][0], time.monotonic() - started

        cold, metrics["cold_overview_seconds"] = plot(request)
        assert cold["total_points"] == coverage["count"] and cold["returned_points"] <= 1800
        warm, metrics["warm_overview_seconds"] = plot(request)
        assert warm["total_points"] == cold["total_points"] and warm["returned_points"] <= 1800
        assert warm.get("cache_hit")
        for operation, result in (("cold", cold), ("warm", warm)):
            for row in result["rows"][::max(1, len(result["rows"]) // 7)]:
                timestamp = int(row["timestamp_ns"])
                actual = archive.observations(args.channel, start=timestamp, end=timestamp + 1)
                original = next(value for value in actual if value["segment_uuid"] == row["segment_uuid"]
                                and value["record_id"] == row["record_id"] and value["sample_id"] == row["sample_id"])
                assert original["value"] == row["value"] and original["qc"] == row["qc"]
        left, right = int(coverage["start_ns"]), int(coverage["end_ns"])
        # Cruises can contain multi-day gaps. Choose a populated interval from
        # actual returned source points rather than timing an empty quarter.
        zoom_left = int(warm["rows"][len(warm["rows"]) // 3]["timestamp_ns"])
        zoom_right = int(warm["rows"][2 * len(warm["rows"]) // 3]["timestamp_ns"]) + 1
        zoom, metrics["warm_zoom_seconds"] = plot({**request, "start": str(zoom_left), "end": str(zoom_right)})
        assert zoom.get("cache_hit") and zoom["returned_points"] <= 1800 and zoom["total_points"] > 0
        metrics.update(native_points=cold["total_points"], overview_points=cold["returned_points"],
                       warm_overview_cache_hit=True, zoom_points=zoom["total_points"], zoom_cache_hit=True)

        grid = {**request, "mode": "series", "start": str(left), "end": str(left + 20001 * 1000000),
                "step_seconds": .001, "max_points": 1200}
        series, metrics["exact_grid_overview_seconds"] = plot(grid)
        assert series["total_points"] == 20001 and series["returned_points"] <= 1200
        assert all((int(row["timestamp_ns"]) - left) % 1000000 == 0 for row in series["rows"])
        cursor, identities = None, set()
        for index in range(3):
            response = client.post(base + "/observations", json={**request, "page_size": 1000, "cursor": cursor})
            assert response.status_code == 200, response.text
            page = response.json()
            assert len(page["rows"]) == 1000 and page["has_more"]
            for row in page["rows"]:
                identity = row["segment_uuid"], row["record_id"], row["sample_id"]
                assert identity not in identities
                identities.add(identity)
            cursor = page["next_cursor"]
        metrics["paged_native_observations_verified"] = len(identities)
        started = time.monotonic()
        response = client.post(base + "/exports", json=grid)
        assert response.status_code == 202, response.text
        exported = await_job(client, base + "/exports/" + response.json()["job_id"], terminal="complete")
        downloaded = client.get(base + "/exports/" + exported["job_id"] + "/download")
        assert downloaded.status_code == 200
        rows = list(csv.DictReader(io.StringIO(downloaded.text)))
        assert len(rows) == 20001
        assert [int(row["timestamp_ns"]) for row in rows] == list(range(left, left + 20001 * 1000000, 1000000))
        metrics.update(exact_grid_points=20001, exact_grid_export_rows=len(rows),
                       exact_grid_export_seconds=time.monotonic() - started,
                       export_sha256=hashlib.sha256(downloaded.content).hexdigest())
    metrics["measurement_fingerprint_unchanged"] = _metadata_fingerprint(archive) == before
    assert metrics["measurement_fingerprint_unchanged"]
    # macOS resource.ru_maxrss uses bytes. This includes the downloaded CSV and
    # test-client objects, not just the bounded plot worker.
    metrics["process_peak_rss_native_units"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    metrics["passed"] = True
    (output / "results.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(json.dumps(metrics, indent=2), flush=True)


if __name__ == "__main__":
    main()
