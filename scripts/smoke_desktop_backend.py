#!/usr/bin/env python3
"""Exercise the frozen service offline, including PyArrow and large exact grids."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
from http.cookiejar import CookieJar
import io
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener


def smoke(backend: Path, output: Path):
    from icyseas_ias.demo import create_demo
    output.mkdir(parents=True, exist_ok=True)
    executable = backend.resolve()
    environment = {key: value for key, value in os.environ.items() if key not in {"PYTHONHOME", "PYTHONPATH"}}
    environment["PATH"] = ""
    token = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix="desktop-smoke-", dir=output) as temporary:
        workspace = Path(temporary).resolve()
        archives = workspace / "archives"
        archives.mkdir()
        original = create_demo(archives / "sqlite-demo")
        original.compact(archives / "parquet-demo", retention="inline")

        def scientific_bytes():
            # Coverage statistics may legitimately update the derived catalog.
            # Hash retained acquisitions, configuration revisions and manifests.
            root = archives / "parquet-demo"
            return {str(path.relative_to(root)): sha256(path.read_bytes()).hexdigest()
                    for path in root.rglob("*") if path.is_file()
                    and (path.relative_to(root).parts[0] in {"streams", "revisions", "originals"}
                         or path.name in {"format.json", "instruments.toml", "sources_manifest.json"})}

        fixture_hashes = scientific_bytes()
        with (output / "backend-stderr.log").open("w", encoding="utf-8") as errors:
            process = subprocess.Popen([str(executable)], cwd=workspace, env=environment,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                       text=True, encoding="utf-8")
            try:
                process.stdin.write(json.dumps({"protocol_version": 1, "token": token, "workspace": str(workspace)}) + "\n")
                process.stdin.flush()
                received = queue.Queue()
                threading.Thread(target=lambda: received.put(process.stdout.readline()), daemon=True).start()
                line = received.get(timeout=30)
                ready = json.loads(line)
                assert token not in line
                if ready.get("event") != "ready":
                    raise RuntimeError("The frozen service did not become ready; check backend-stderr.log.")
                base = ready["url"]
                cookies = CookieJar()
                browser = build_opener(HTTPCookieProcessor(cookies))

                def get(path, body=None, *, bearer=True, raw=False, method=None, expected_status=None):
                    headers = {"Content-Type": "application/json"}
                    if bearer:
                        headers["Authorization"] = "Bearer " + token
                    request = Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                      headers=headers, method=method)
                    try:
                        with browser.open(request, timeout=30) as response:
                            if expected_status is not None:
                                assert response.status == expected_status, response.status
                            data = response.read()
                            return data if raw else json.loads(data)
                    except HTTPError as error:
                        if error.code == expected_status:
                            data = error.read()
                            return data if raw else json.loads(data)
                        raise RuntimeError(f"Desktop request failed with HTTP {error.code}.") from None

                try:
                    get("/api/ias/workspace", bearer=False)
                except RuntimeError as error:
                    assert "401" in str(error)
                else:
                    raise AssertionError("The private service accepted an unauthenticated request")
                opened = get("/__desktop__/session?token=" + token, bearer=False, raw=True)
                assert b"location.replace" in opened and token.encode() not in opened
                assert b"_app/immutable/" in get("/", bearer=False, raw=True)
                # This proves the frozen PyArrow libraries can open a separately
                # produced snapshot, rather than merely importing a module.
                registered = get("/api/ias/archives", {"path": "parquet-demo"})
                archive = "/api/ias/archives/" + registered["id"]
                overview = get(archive + '/metadata?detail=overview')
                assert overview['metadata_detail'] == 'overview' and overview['coverage_status'] == 'estimated'
                assert overview['coverage']['ctd.01.temperature']['count'] is None
                assert b'_app/immutable/' in get('/archives/' + registered['id'] + '/settings', raw=True)
                metadata = get(archive + "/metadata")
                assert metadata['coverage_status'] == 'exact'
                start = int(metadata["coverage"]["ctd.01.temperature"]["start_ns"])
                selection = {"channels": ["ctd.01.temperature"], "mode": "series", "start": str(start),
                             "end": str(start + 20_001), "step_seconds": 1e-9, "max_points": 60}

                def wait(job, url, terminal):
                    deadline = time.monotonic() + 30
                    while job["status"] in {"queued", "running"}:
                        if time.monotonic() > deadline:
                            raise TimeoutError("The frozen service job timed out")
                        time.sleep(.05)
                        job = get(url + job["job_id"])
                    assert job["status"] == terminal, job
                    return job

                plot = wait(get(archive + "/query/start", selection), archive + "/query/jobs/", "completed")
                series = plot["result"]["series"][0]
                assert series["total_points"] == 20_001 and series["returned_points"] <= 60
                page = get(archive + "/observations", {**selection, "page_size": 1000})
                second = get(archive + "/observations", {**selection, "page_size": 1000, "cursor": page["next_cursor"]})
                assert len(page["rows"]) == len(second["rows"]) == 1000
                assert int(second["rows"][0]["timestamp_ns"]) == start + 1000
                exported = wait(get(archive + "/exports", selection), archive + "/exports/", "complete")
                csv_data = get(exported["download_url"], raw=True)
                rows = list(csv.DictReader(io.StringIO(csv_data.decode())))
                assert len(rows) == 20_001
                assert [int(row["timestamp_ns"]) for row in rows] == list(range(start, start + 20_001))
                profile = {"name": "Frozen retrieval review", "channels": {"ctd.01.temperature": {
                    "smoothing": {"method": "lowpass", "time_constant_seconds": .1,
                                  "max_gap_seconds": 1, "warmup_seconds": 0},
                    "interpolation": {"method": "nearest", "max_distance_seconds": .1},
                    "flags": {"gross_range": {"fail": [-100, 100]}}
                }}}
                saved = get(archive + '/analysis-profiles', {'profile': profile})
                assert get(archive + '/analysis-profiles')['profiles'][0]['revision'] == saved['revision']
                processed_selection = {"channels": ["ctd.01.temperature"], "mode": "series",
                    "start": str(start + 1_000_000_000), "end": str(start + 3_000_000_000),
                    "step_seconds": .25, "analysis": saved['profile']}
                processed = get(archive + '/query', processed_selection)
                processed_rows = processed['series'][0]['rows']
                assert len(processed_rows) == 8
                assert processed['analysis_profile_digest'] == saved['revision']
                assert all('source_qc' in row and 'output_qc' in row for row in processed_rows)
                inspected = get(archive + '/observations', {**processed_selection, 'page_size': 100})
                assert [row['value'] for row in inspected['rows']] == [row['value'] for row in processed_rows]
                processed_export = wait(get(archive + '/exports', processed_selection), archive + '/exports/', 'complete')
                processed_csv = get(processed_export['download_url'], raw=True)
                manifest = get(processed_export['manifest_url'])
                assert manifest['analysis_profile_digest'] == saved['revision']
                assert manifest['csv']['sha256'] == sha256(processed_csv).hexdigest()
                assert manifest['csv']['rows'] == 8
                assert manifest['analysis_profile'] == saved['profile']
                depth_recipe = {
                    "name": "Frozen TEOS-10 depth",
                    "transformations": [{
                        "formula": "depth", "version": 1, "stage": "derived",
                        "stream": "ctd.01.csv", "inputs": {"pressure": "ctd.01.pressure"},
                        "constants": {"latitude": 45}, "output": "test.depth",
                    }],
                }
                frozen_depth = get(archive + "/query", {
                    "channels": ["test.depth"], "mode": "native", "analysis": depth_recipe,
                    "start": str(start), "end": str(start + 1_000_000_000),
                })
                assert any(row["value"] is not None for row in frozen_depth["series"][0]["rows"])
                assert frozen_depth["transformations"]["formulas"][0]["id"] == "depth"
                aggregate_profile = {"name": "Frozen aggregation", "channels": {"ctd.01.temperature": {
                    "aggregation": {"method": "mean", "window_seconds": 1, "alignment": "trailing"}
                }}}
                aggregated = get(archive + '/query', {**processed_selection, 'analysis': aggregate_profile})
                assert aggregated['series'][0]['total_points'] == 8
                assert any(row['status'] == 'aggregated' for row in aggregated['series'][0]['rows'])
                # Manual review is an archive-local backend operation. Use only
                # this synthetic fixture, including a target absent from plots.
                review_url = archive + '/manual-flags'
                empty_review = get(review_url)
                assert empty_review['flags'] == []
                native_selection = {'channels': ['ctd.01.temperature'], 'mode': 'native',
                    'start': str(start + 1_000_000_000), 'end': str(start + 2_100_000_000)}
                native_before = get(archive + '/query', native_selection)['series'][0]['rows']
                review_request = {'start': str(start + 1_000_000_001), 'end': str(start + 2_000_000_001),
                    'channels': ['ctd.01.temperature', 'ctd.01.pressure'], 'flag': 4,
                    'reason': 'Synthetic smoke test: sensor fouled', 'reviewer': 'Desktop smoke fixture',
                    'expected_revision': empty_review['revision']}
                reviewed = get(review_url, review_request, expected_status=201)
                period = reviewed['flag']
                assert period['start_ns'] == review_request['start'] and period['end_ns'] == review_request['end']
                assert set(period['channels']) == {'ctd.01.temperature', 'ctd.01.pressure'}
                assert get(review_url) == {'revision': reviewed['revision'], 'flags': reviewed['flags']}
                assert 'detail' in get(review_url, review_request, expected_status=409)
                native_review = get(archive + '/query', {
                    **native_selection, 'manual_flags_revision': reviewed['revision']})
                assert native_review['manual_flags_revision'] == reviewed['revision']
                native_rows = native_review['series'][0]['rows']
                assert any(int(row['timestamp_ns']) == start + 1_000_000_000
                           and 'manual_qc' not in row for row in native_rows)
                marked_native = [row for row in native_rows if row.get('manual_qc') == 4]
                assert marked_native and all(period['id'] in {item['id'] for item in row['manual_flags']}
                                             for row in marked_native)
                assert all('original_qc' in row and 'original_qc_results' in row for row in marked_native)
                hidden_review = get(archive + '/query', {**native_selection,
                    'channels': ['ctd.01.pressure'], 'manual_flags_revision': reviewed['revision']})
                assert any(row.get('manual_qc') == 4 for row in hidden_review['series'][0]['rows'])
                reviewed_selection = {**processed_selection, 'manual_flags_revision': reviewed['revision']}
                reviewed_processed = get(archive + '/query', reviewed_selection)
                marked_processed = [row for row in reviewed_processed['series'][0]['rows']
                                    if row.get('manual_qc') == 4]
                assert marked_processed and all(period['id'] in {item['id'] for item in row['manual_flags']}
                                                for row in marked_processed)
                assert all('source_qc' in row and 'output_qc' in row for row in marked_processed)
                reviewed_export = wait(get(archive + '/exports', reviewed_selection), archive + '/exports/', 'complete')
                reviewed_csv = get(reviewed_export['download_url'], raw=True)
                reviewed_manifest = get(reviewed_export['manifest_url'])
                assert reviewed_manifest['manual_flags']['revision'] == reviewed['revision']
                assert reviewed_manifest['manual_flags']['flags'] == reviewed['flags']
                assert reviewed_manifest['manual_flags']['version']
                assert reviewed_manifest['csv']['sha256'] == sha256(reviewed_csv).hexdigest()
                reviewed_csv_rows = list(csv.DictReader(io.StringIO(reviewed_csv.decode())))
                assert len(reviewed_csv_rows) == 8
                assert any(row['manual_qc'] == '4' and period['id'] in row['manual_flags']
                           for row in reviewed_csv_rows)
                revised = get(review_url + '/' + period['id'], {**review_request,
                    'flag': 3, 'reason': 'Synthetic review: suspect period',
                    'expected_revision': reviewed['revision']}, method='PATCH')
                assert revised['flag']['flag'] == 3 and revised['revision'] != reviewed['revision']
                assert 'detail' in get(archive + '/query', reviewed_selection, expected_status=409)
                retracted = get(review_url + '/' + period['id'] + '/retract', {
                    'expected_revision': revised['revision'], 'reason': 'Synthetic inspection cleared sensor',
                    'reviewer': 'Desktop smoke fixture'})
                assert retracted['flag']['active'] is False
                review_history = get(review_url + '/' + period['id'] + '/history')
                assert [event['operation'] for event in review_history['history']] == ['create', 'revise', 'retract']
                assert review_history['history'][-1]['reason'] == 'Synthetic inspection cleared sensor'
                restored = get(archive + '/query', {**native_selection,
                    'manual_flags_revision': retracted['revision']})
                assert restored['series'][0]['rows'] == native_before
                assert scientific_bytes() == fixture_hashes
                # Native-selected folders are not confined to the old input root.
                from icyseas_ias.dpi_registry import PUBLISHERS
                selected_source = workspace / 'elsewhere' / 'Selected source logs – Δ'
                publisher = selected_source / 'CTD 1 Publisher'
                publisher.mkdir(parents=True)
                source_bytes = PUBLISHERS['CTD 1 Publisher'].header.encode() + b'\r\n3740446904.66475105,12,34,10,9,33,1450\r\n'
                (publisher / 'ctd.csv').write_bytes(source_bytes)
                location = get('/__desktop__/workspace/folder', {'kind': 'imports', 'path': str(selected_source)})
                assert location['import_root'] == str(selected_source)
                assert any(item['path'] == 'CTD 1 Publisher/ctd.csv' for item in get('/api/ias/candidates')['sources'])
                checked = get('/api/ias/publishers/preflight', {'path': '.', 'time_reference': 'labview-system'})
                assert checked['ready'] and checked['path'] == '.'
                queued = get('/api/ias/publishers/jobs', {'name': 'selected-source-publishers', 'preflight_id': checked['id']})
                deadline = time.monotonic() + 30
                while True:
                    imported = get('/api/ias/jobs/' + queued['id'])
                    if imported['status'] not in {'queued', 'running'}:
                        break
                    assert time.monotonic() < deadline, 'Selected-folder import did not finish'
                    time.sleep(.05)
                assert imported['status'] == 'completed', imported
                assert imported['record_count'] == 1 and imported['reconciliation']['passed']
                assert (publisher / 'ctd.csv').read_bytes() == source_bytes
                different_source = workspace / 'different source'
                different_source.mkdir()
                get('/__desktop__/workspace/folder', {'kind': 'imports', 'path': str(different_source)})
                rejected = get('/api/ias/publishers/jobs', {'name': 'stale-selected-root', 'preflight_id': checked['id']}, expected_status=422)
                assert 'Source folder changed' in rejected['detail']
                get('/__desktop__/workspace/folder', {'kind': 'imports', 'path': str(selected_source)})
                process.stdin.write('{"command":"shutdown"}\n')
                process.stdin.flush()
                process.wait(timeout=30)
                assert process.returncode == 0
                assert token not in process.stdout.read()
                # A newly launched frozen process must reuse exact statistics,
                # without relying on the first process's in-memory cache.
                process = subprocess.Popen([str(executable)], cwd=workspace, env=environment,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True, encoding='utf-8')
                process.stdin.write(json.dumps({'protocol_version': 1, 'token': token, 'workspace': str(workspace)}) + '\n')
                process.stdin.flush()
                restarted = queue.Queue()
                threading.Thread(target=lambda: restarted.put(process.stdout.readline()), daemon=True).start()
                fresh = json.loads(restarted.get(timeout=30))
                assert fresh['event'] == 'ready'
                base = fresh['url']
                reused = get(archive + '/metadata?detail=overview')
                assert reused['coverage_status'] == 'exact'
                assert reused['coverage']['ctd.01.temperature'] == metadata['coverage']['ctd.01.temperature']
                assert get(review_url) == {'revision': retracted['revision'], 'flags': retracted['flags']}
                assert len(get(review_url + '/' + period['id'] + '/history')['history']) == 3
                assert get('/api/ias/workspace')['import_root'] == str(selected_source)
                process.stdin.write('{"command":"shutdown"}\n')
                process.stdin.flush()
                process.wait(timeout=30)
                assert process.returncode == 0
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        assert token not in (output / "backend-stderr.log").read_text()
    report = {"passed": True, "protocol_version": 1, "backend": str(executable),
              "path_contains_no_python_or_node": True, "unauthenticated_requests_denied": True,
              "cookie_bootstrap": True, "frozen_parquet_read": True,
              "exact_grid_points": 20_001, "bounded_overview_points": series["returned_points"],
              "full_resolution_pages": 2000, "complete_csv_rows": len(rows), "graceful_shutdown": True}
    report.update(analysis_profiles=True, versioned_teos10_depth=True, backend_lowpass=True, explicit_nearest=True,
                  processed_plot_page_export_equal=True, processing_manifest_csv_hash=True,
                  backend_aggregation=True, fast_metadata_overview=True,
                  dedicated_settings_route=True, exact_metadata_survives_restart=True,
                  exact_manual_interval=True, manual_hidden_target=True, manual_revision_conflict=True,
                  manual_native_processed_evidence=True, manual_export_manifest=True,
                  manual_edit_retract_history=True, manual_review_survives_restart=True,
                  scientific_fixture_hashes_unchanged=True, selected_source_folder=True,
                  selected_publisher_root=True, stale_source_preflight_rejected=True, source_folder_survives_restart=True)
    (output / "backend-smoke.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    smoke(args.backend, args.output.resolve())


if __name__ == "__main__":
    main()
