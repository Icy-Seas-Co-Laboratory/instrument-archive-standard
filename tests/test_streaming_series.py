"""Unbounded grids retain scalar evaluation semantics without per-point reads."""
from __future__ import annotations

import json
from itertools import islice

import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry import storage
from icyseas_telemetry.query import QueryCancelledError
from test_query_api import CONFIG

CHANNEL = "test.01.temperature"
HEADING = "test.01.heading"
STREAM = "test.01.data"


def create(tmp_path, method="linear", layout="compact"):
    config = tmp_path / "config.toml"
    declaration = f'method = "{method}"'
    if method == "nearest":
        declaration += "\nmax_distance_seconds = 3"
    config.write_text(CONFIG.replace('method = "linear"', declaration))
    return Archive.create(tmp_path / "archive", config, storage_layout=layout)


def append(writer, timestamp, value, index=0):
    writer.append(STREAM, json.dumps({"temperature": value, "heading": value}),
                  event_time_ns=timestamp, acquisition_time_ns=index)


@pytest.mark.parametrize("layout", ["compact", "legacy"])
@pytest.mark.parametrize("method", ["none", "previous", "nearest", "linear", "circular_linear"])
def test_grid_equals_scalar_with_duplicates_late_values_missing_and_gaps(tmp_path, layout, method):
    archive = create(tmp_path, method, layout)
    with archive.writer(segment_seconds=1e6) as writer:
        with writer.batch():
            for index, (instant, value) in enumerate([
                (0, 359), (2_000_000_000, 1), (2_000_000_000, 3),
                (1_000_000_000, 7), (4_000_000_000, None), (25_000_000_000, 20),
            ]):
                append(writer, instant, value, index)
        writer.seal()
    result = list(archive.iter_series(-1_000_000_000, 27_000_000_000, .5, [CHANNEL, HEADING]))
    assert len(result) == 56
    for point in result:
        assert point["values"] == archive.at(point["timestamp_ns"], [CHANNEL, HEADING])


def test_more_than_ten_thousand_grid_values_read_sources_once_and_keep_nanoseconds(tmp_path, monkeypatch):
    archive = create(tmp_path)
    with archive.writer() as writer:
        append(writer, 1, 0)
        append(writer, 20_001, 10, 1)
        writer.seal()
    calls = []
    original = storage.read_observations

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(storage, "read_observations", counted)
    result = list(archive.iter_series(1, 20_002, .000000001, [CHANNEL]))
    assert len(result) == 20_001
    assert result[0]["timestamp_ns"] == 1
    assert result[-1]["timestamp_ns"] == 20_001
    assert result[10_000]["values"][0]["value"] == 5
    assert result[-1]["values"][0]["method"] == "exact"
    assert len(calls) == 2
    with pytest.raises(ValueError, match="10000 evaluated values"):
        archive.series(1, 20_002, .000000001, [CHANNEL])


@pytest.mark.parametrize("layout", ["compact", "legacy"])
def test_dense_duplicate_groups_across_source_pages_use_scalar_identity(tmp_path, layout):
    archive = create(tmp_path, layout=layout)
    with archive.writer(segment_seconds=1e6) as writer:
        with writer.batch():
            append(writer, 0, 0)
            for index in range(1200):
                append(writer, 10_000, index, index + 1)
            append(writer, 20_000, 1200, 1201)
        writer.seal()
    points = list(archive.iter_series(0, 20_001, .000005, [CHANNEL]))
    assert len(points) == 5
    for point in points:
        assert point["values"] == archive.at(point["timestamp_ns"], [CHANNEL])
    assert points[2]["values"][0]["value"] == 1199


def test_grid_reuses_each_sources_revision_policy(tmp_path):
    archive = create(tmp_path)
    with archive.writer() as writer:
        append(writer, 0, 0)
        append(writer, 1_000_000_000, 10, 1)
        writer.seal()
    config = archive.root / "instruments.toml"
    config.write_text(config.read_text().replace('method = "linear"', 'method = "previous"'))
    with archive.writer() as writer:
        append(writer, 3_000_000_000, 30, 2)
        append(writer, 4_000_000_000, 40, 3)
        writer.seal()
    points = list(archive.iter_series(-1, 6_000_000_000, .5, [CHANNEL]))
    for point in points:
        assert point["values"] == archive.at(point["timestamp_ns"], [CHANNEL])
    middle = archive.at(2_000_000_000, [CHANNEL])[0]
    assert middle["reason"] == "configuration_revision_boundary"
    held = archive.at(3_500_000_000, [CHANNEL])[0]
    assert held["method"] == "previous" and held["value"] == 30


def test_cancellation_stops_grid_before_consuming_remaining_values(tmp_path):
    archive = create(tmp_path)
    stopped = False
    iterator = archive.iter_series(0, 1_000_000_000, .000000001, [CHANNEL], cancelled=lambda: stopped)
    assert len(list(islice(iterator, 5))) == 5
    stopped = True
    with pytest.raises(QueryCancelledError, match="cancelled"):
        next(iterator)


def test_closing_grid_does_not_read_later_source_pages(tmp_path, monkeypatch):
    archive = create(tmp_path)
    original = storage.read_observations
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(storage, "read_observations", counted)
    iterator = archive.iter_series(0, 10**12, .000000001, [CHANNEL])
    next(iterator)
    iterator.close()
    assert len(calls) == 2


def test_streamed_grid_has_the_same_values_after_parquet_export(tmp_path):
    pytest.importorskip("pyarrow")
    archive = create(tmp_path)
    with archive.writer() as writer:
        append(writer, 0, 359)
        append(writer, 1_000_000_000, 1, 1)
        append(writer, 1_000_000_000, 3, 2)
        append(writer, 3_000_000_000, 7, 3)
        writer.seal()
    archive.compact(tmp_path / "parquet", retention="inline")
    exported = Archive.open(tmp_path / "parquet")
    source = list(archive.iter_series(-1, 4_000_000_000, .25, [CHANNEL, HEADING]))
    result = list(exported.iter_series(-1, 4_000_000_000, .25, [CHANNEL, HEADING]))
    assert result == source
