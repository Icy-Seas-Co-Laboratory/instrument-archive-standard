"""A sealed Parquet snapshot supports complete selections beyond one API page."""
import csv
import io

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.explorer_queries import create_science_router
from test_explorer_queries import CHANNEL, build


def test_large_parquet_plot_paging_and_full_export(tmp_path):
    pytest.importorskip("pyarrow")
    original, _ = build(tmp_path, count=12005)
    original.compact(tmp_path / "parquet", retention="inline")
    archive = Archive.open(tmp_path / "parquet")
    app = FastAPI()
    app.include_router(create_science_router(lambda _: archive, cache_root=tmp_path / "cache"))
    endpoint = "/explorer/archives/parquet"
    with TestClient(app) as client:
        response = client.post(endpoint + "/query", json={"channels": [CHANNEL], "max_points": 60})
        assert response.status_code == 200, response.text
        overview = response.json()["series"][0]
        assert overview["total_points"] == 12005 and overview["returned_points"] <= 60
        assert min(row["value"] for row in overview["rows"]) == -999
        assert max(row["value"] for row in overview["rows"]) == 999
        cursor, rows = None, []
        while True:
            response = client.post(endpoint + "/observations", json={"channels": [CHANNEL],
                                   "page_size": 1000, "cursor": cursor})
            assert response.status_code == 200, response.text
            page = response.json()
            rows.extend(page["rows"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        assert len(rows) == len({(row["segment_uuid"], row["sample_id"]) for row in rows}) == 12005
        exported = client.get(endpoint + "/export.csv", params={"channels": CHANNEL})
        assert exported.status_code == 200, exported.text
        csv_rows = list(csv.DictReader(io.StringIO(exported.text)))
        assert len(csv_rows) == len(rows)
        assert [row["timestamp_ns"] for row in csv_rows] == [row["timestamp_ns"] for row in rows]
