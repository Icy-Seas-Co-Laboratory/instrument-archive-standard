"""Bounded, source-backed query and portability checks for a converted DPI archive.

Run these after conversion and full source reconciliation. Query checks sample
actual endpoints; they complement rather than replace every-record verification.
No original deployment files are read or changed.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import itertools
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any
from uuid import uuid4

from . import storage
from .api import create_app
from .dpi_registry import PUBLISHERS
from .query import QueryService
from .timeutil import format_ns


def _write(output: Path, filename: str, result: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / filename).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _record_for_sample(root: Path, sample: dict) -> dict:
    """Resolve the public composite identity in either supported segment layout."""
    with storage.connect_read(root / "catalog.sqlite") as db:
        segment = db.execute("SELECT path FROM segments WHERE segment_uuid=?", (sample["segment_uuid"],)).fetchone()
    _require(segment is not None, "sample segment missing from catalog")
    path = storage.safe_path(root, segment['path'])
    from . import compact
    with storage.segment_connection(path) as db:
        if compact.is_compact(db):
            if path.suffix == '.parquet':
                from .columnar import iter_physical_rows
                timestamp = sample['event_time_ns']
                rows = iter_physical_rows(path, start=timestamp,
                    end=timestamp+1 if timestamp is not None and timestamp < 2**63-1 else None)
            else:
                rows = db.execute('SELECT * FROM records WHERE record_id=?', (sample['record_id'],))
            physical = next((row for row in rows if row['record_id'] == sample['record_id']), None)
            _require(physical is not None, 'sample record is missing')
            linked = next(compact.decode_samples(db, physical, [sample['channel_key']]), None)
            _require(linked is not None and linked['sample_id'] == sample['sample_id'], 'sample identity does not resolve')
            record = storage.resolve_native_payload(root, compact.decode_record(db, physical))
            record['channel_key'] = linked['channel_key']
        else:
            record = db.execute("SELECT r.*,s.channel_key FROM records r JOIN samples s USING(record_id) "
                            "WHERE r.record_id=? AND s.sample_id=?",
                            (sample["record_id"], sample["sample_id"])).fetchone()
    _require(record is not None, "sample does not resolve to its original record")
    result = dict(record)
    result["source_provenance"] = json.loads(result["source_provenance"])
    result["source_timestamp"] = json.loads(result["source_timestamp"])
    _require(result["channel_key"] == sample["channel_key"], "sample/record association changed channel")
    return result


def _check_record_value(root: Path, sample: dict, channel: Any, stream_key: str) -> dict:
    record = _record_for_sample(root, sample)
    publisher = next(p for p in PUBLISHERS.values() if p.stream_key == stream_key)
    row = next(csv.reader(io.StringIO(record["native_payload"].decode("utf-8"))))
    text = row[publisher.fieldnames.index(channel.input_field)]
    expected = None if text in ("", "NA", "NaN") else (
        text if channel.value_type == "text" else int(text) if channel.value_type.startswith(("int", "uint")) else float(text))
    _require(sample["value"] == expected, "materialized value differs from the raw source column")
    _require(record["event_time_ns"] == sample["event_time_ns"], "record/sample timestamp differs")
    _require(record["source_timestamp"] == row[0], "native timestamp text differs from raw record")
    provenance = record["source_provenance"]
    retained = storage.safe_path(root, provenance["retained_path"])
    # Read only through the selected physical line, not the entire retained file.
    with retained.open("rb") as original:
        line = next(itertools.islice(original, provenance["ordinal"] - 1, provenance["ordinal"]), None)
    _require(line == record["native_payload"], "retained source ordinal differs from original record bytes")
    return {"record_id": sample["record_id"], "sample_id": sample["sample_id"],
            "segment_uuid": sample["segment_uuid"], "event_time_ns": sample["event_time_ns"],
            "source_timestamp": record["source_timestamp"], "value": sample["value"],
            "qc": sample["qc"], "raw_sha256": hashlib.sha256(record["native_payload"]).hexdigest(),
            "source_provenance": provenance}


def run_checks(archive: Path, output: Path) -> dict:
    """Check real coverage, exact-only semantics, source links, and seven routes.

    Requires the test extra for local FastAPI TestClient; no network is used.
    Results go to ``output/query_checks.json``. A failed check is reported with
    passed=false; setup or unexpected I/O errors are also recorded explicitly.
    """
    archive, output = Path(archive).resolve(), Path(output).resolve()
    result: dict[str, Any] = {"passed": False, "scope": "bounded source-backed query checks; not full reconciliation",
                              "errors": [], "streams": {}, "http": {}}
    try:
        try:
            from fastapi.testclient import TestClient
        except ImportError as exc:
            raise RuntimeError("Query verification requires httpx; install with python -m pip install -e '.[test]'") from exc
        query = QueryService.open(archive)
        selected = []
        for stream in query.config.streams().values():
            channel = next((c for c in stream.channels if c.key.endswith(".temperature")), stream.channels[0])
            first_rows = query.observations(channel.key, limit=1)
            if not first_rows:
                result["streams"][stream.key] = {"status": "no_materialized_observations"}
                continue
            first = first_rows[0]
            last = storage.read_observations(archive, channel.key, limit=1, reverse=True)[0]
            _require(first["event_time_ns"] is not None and last["event_time_ns"] is not None,
                     f"{stream.key}: UTC interpretation required for time-query checks")
            first_evidence = _check_record_value(archive, first, channel, stream.key)
            last_evidence = _check_record_value(archive, last, channel, stream.key)
            latest = query.latest(channel.key, as_of=last["event_time_ns"])
            _require(latest["status"] == "observed" and latest["value"] == last["value"],
                     f"{stream.key}: latest at discovered last time differs from last observation")
            _require(latest["source_timestamps_ns"] == [last["event_time_ns"]], "latest references wrong event time")
            exact = query.observations(channel.key, start=first["event_time_ns"], end=first["event_time_ns"] + 1, limit=10)
            _require(bool(exact) and all(r["event_time_ns"] == first["event_time_ns"] for r in exact),
                     "one-nanosecond interval violated boundaries")
            excluded = query.observations(channel.key, start=first["event_time_ns"] - 1, end=first["event_time_ns"], limit=1)
            _require(not excluded, "end-exclusive interval included the endpoint")
            result["streams"][stream.key] = {"channel": channel.key, "first": first_evidence,
                                            "last": last_evidence, "latest_at": format_ns(last["event_time_ns"]),
                                            "half_open_boundary_passed": True}
            selected.append((stream, channel, first, last))
        _require(bool(selected), "no timed observations available")
        stream, channel, first, last = next((item for item in selected if item[0].key.startswith("ctd.")), selected[0])
        timestamp = first["event_time_ns"]
        channel_keys = [c.key for c in stream.channels]
        # Include one representative per other publisher to demonstrate why
        # asynchronous streams cannot be silently aligned with exact-only rules.
        channel_keys += [item[1].key for item in selected if item[0].key != stream.key]
        synchronized = query.at(timestamp, channels=channel_keys)
        for value in synchronized:
            observations = query.observations(value["channel"], start=timestamp, end=timestamp + 1, limit=10)
            if observations:
                expected = observations[-1]
                _require(value["status"] == "observed" and value["value"] == expected["value"], "exact synchronized value changed")
            else:
                _require(value["status"] == "unavailable" and value["reason"] == "no_exact_observation",
                         "asynchronous stream was silently interpolated")
        _require(synchronized[0]["value"] == first["value"], "anchor stream exact value changed")
        result["synchronized"] = {"timestamp": format_ns(timestamp), "values": synchronized}
        # Start one nanosecond after an observed time; a one-Hz query is allowed
        # to return missing values when its grid has no exact source observation.
        series = query.series(timestamp + 1, timestamp + 3_000_000_001, channels=[channel.key])
        _require(len(series) == 3, "1 Hz series has wrong half-open grid length")
        unavailable = 0
        for point in series:
            actual = query.observations(channel.key, start=point["timestamp_ns"], end=point["timestamp_ns"] + 1, limit=1)
            value = point["values"][0]
            if actual:
                _require(value["value"] == actual[0]["value"] and value["status"] == "observed", "series exact value changed")
            else:
                unavailable += 1
                _require(value["value"] is None and value["reason"] == "no_exact_observation", "series invented interpolated values")
        _require(unavailable > 0, "off-grid exact-only test did not exercise an unavailable value")
        result["series_1_hz"] = {"points": series, "unavailable_points": unavailable,
                                  "interpretation": "regular grid requests do not authorize interpolation"}
        instant, end = format_ns(timestamp), format_ns(timestamp + 1)
        requests = [
            ("/v1/archive", {}), ("/v1/channels", {}),
            (f"/v1/channels/{channel.key}/latest", {"as_of": format_ns(last["event_time_ns"])}),
            ("/v1/records", {"stream": stream.key, "start": instant, "end": end, "limit": 1}),
            ("/v1/observations", {"channel": channel.key, "start": instant, "end": end, "limit": 1}),
            ("/v1/at", {"timestamp": instant, "channels": channel_keys}),
            ("/v1/series", {"start": format_ns(timestamp + 1), "end": format_ns(timestamp + 3_000_000_001),
                            "step_seconds": 1, "channels": [channel.key]}),
        ]
        with TestClient(create_app(archive)) as client:
            for route, parameters in requests:
                response = client.get(route, params=parameters)
                _require(response.status_code == 200, f"{route}: HTTP {response.status_code}: {response.text[:500]}")
                body = response.json()
                result["http"][route] = {"status_code": response.status_code,
                                          "returned_items": len(body) if isinstance(body, list) else 1}
                if route == "/v1/records":
                    raw = _record_for_sample(archive, first)["native_payload"]
                    _require(base64.b64decode(body[0]["native_payload"]) == raw, "HTTP base64 payload differs from original bytes")
                elif route == "/v1/observations":
                    _require(body[0]["value"] == first["value"], "HTTP observation value differs from Python")
                elif route.endswith("/latest"):
                    _require(body["value"] == last["value"], "HTTP latest differs from discovered last observation")
                elif route == "/v1/at":
                    _require(body == synchronized, "HTTP synchronization differs from Python")
                elif route == "/v1/series":
                    _require(body == series, "HTTP series differs from Python")
        result["passed"] = True
    except (AssertionError, ValueError, OSError, RuntimeError, KeyError, StopIteration) as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    _write(output, "query_checks.json", result)
    return result


def verify_copy(archive: Path, output: Path) -> dict:
    """Validate an independent temporary copy while its original is unavailable.

    Call only with a closed, sealed archive. A temporary sibling rename of the
    original is always restored; retained deployment sources are never touched.
    APFS cloning is attempted first, with a normal independent copy fallback.
    The complete copied archive is validated and its catalog rebuilt.
    """
    from .archive import Archive

    archive, output = Path(archive).resolve(), Path(output).resolve()
    result: dict[str, Any] = {"passed": False, "errors": [], "original_restored": False}
    hidden = archive.with_name(archive.name + ".portability-" + uuid4().hex)
    renamed = False
    try:
        with storage.connect_read(archive / "catalog.sqlite") as db:
            _require(db.execute("SELECT COUNT(*) FROM segments WHERE sealed=0").fetchone()[0] == 0,
                     "portability verification requires a sealed archive with no active writer")
        with tempfile.TemporaryDirectory(prefix="tas-copy-") as temporary:
            copied = Path(temporary) / "archive"
            try:
                cloning = subprocess.run(["cp", "-cR", str(archive), str(copied)], capture_output=True, text=True)
            except OSError:
                cloning = None
            if cloning is None or cloning.returncode:
                if copied.exists():
                    shutil.rmtree(copied)
                shutil.copytree(archive, copied)
                result["copy_method"] = "independent shutil.copytree"
            else:
                result["copy_method"] = "APFS clone via cp -cR"
            archive.rename(hidden)
            renamed = True
            _require(not archive.exists(), "original archive remained available at its original path")
            reopened = Archive.open(copied)
            query_results = run_checks(copied, Path(temporary) / "checks")
            _require(query_results["passed"], f"copied query checks failed: {query_results['errors']}")
            validation = reopened.validate()
            _require(validation["valid"], f"copied archive failed validation: {validation['errors'][:10]}")
            result["validation"] = validation
            (copied / "catalog.sqlite").unlink()
            rebuilt = reopened.rebuild_index()
            _require(rebuilt > 0, "copied catalog rebuild discovered no segments")
            after = run_checks(copied, Path(temporary) / "after-rebuild")
            _require(after["passed"], f"rebuilt copy query checks failed: {after['errors']}")
            _require(query_results["streams"] == after["streams"], "catalog rebuild changed selected observations")
            result.update(passed=True, original_unavailable_during_checks=True,
                          rebuilt_segments=rebuilt, copied_query_checks_passed=True)
    except (AssertionError, ValueError, OSError, RuntimeError) as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    finally:
        if renamed:
            hidden.rename(archive)
        result["original_restored"] = archive.exists() and not hidden.exists()
    _write(output, "copy_checks.json", result)
    return result
