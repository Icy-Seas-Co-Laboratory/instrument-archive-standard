"""Explorer management exercises the real TAS writer and filesystem boundaries."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import threading
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.cli import main, parser
from icyseas_telemetry.explorer_management import (
    BuildRequest, ExplorerManager, PublisherBuildRequest, PublisherPreflightRequest,
    contained_path, create_explorer_app,
)
from icyseas_telemetry.ingestion import ArchiveWriter

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"


@pytest.fixture
def manager(tmp_path):
    instance = ExplorerManager(tmp_path / "archives", tmp_path / "imports", tmp_path / "state")
    shutil.copyfile(EXAMPLE, instance.import_root / "instruments.toml")
    (instance.import_root / "ctd.csv").write_text("timestamp,temperature_count,salinity,pressure\n2026-01-02T00:00:00.000000001Z,2000,34.5,12.25\n")
    yield instance
    instance.close()


def request(name="imported", **changes):
    return BuildRequest(**{"name": name, "config": "instruments.toml", "sources": [{"path": "ctd.csv", "stream": "ctd.01.csv"}], **changes})


def finish(manager, job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = manager.job(job_id)
        if job["status"] not in {"queued", "running"}:
            return job
        time.sleep(0.01)
    pytest.fail("Import did not finish")


def test_registration_real_metadata_and_registry_persistence(manager):
    archive = Archive.create(manager.archive_root / "existing", EXAMPLE)
    with archive.writer() as writer:
        writer.ingest("ctd.01.csv", manager.import_root / "ctd.csv")
        writer.seal()
    item = manager.register("existing")
    assert item["record_count"] == 1
    assert item["sample_count"] == 3
    assert item["start_ns"] == item["end_ns"] == "1767312000000000001"
    assert item["instrument_count"] == 7 and item["channel_count"] >= 20
    assert item["size_bytes"] > 0 and item["validation"]["valid"]
    assert manager.register("existing")["id"] == item["id"]
    restored = ExplorerManager(manager.archive_root, manager.import_root, manager.state_root)
    try:
        assert restored.archives() == [item]
        assert restored.open_archive(item["id"]).records()[0]["event_time_ns"] == int(item["start_ns"])
    finally:
        restored.close()


def test_invalid_archive_never_registered_and_empty_archive_supported(manager):
    empty = Archive.create(manager.archive_root / "empty", EXAMPLE)
    registered = manager.register("empty")
    assert registered["record_count"] == 0 and registered["start_ns"] is None
    bad = manager.archive_root / "invalid"
    shutil.copytree(empty.root, bad)
    next((bad / "revisions").glob("*.toml")).unlink()
    with pytest.raises(HTTPException) as failure:
        manager.register("invalid")
    assert failure.value.status_code == 422
    assert failure.value.detail["validation"]["valid"] is False
    assert len(manager.archives()) == 1


@pytest.mark.parametrize("label", ["../elsewhere", "/etc/passwd", "nested/../../escape", "./archive", "a\\b", "a\x00b"])
def test_relative_paths_reject_traversal(manager, label):
    with pytest.raises(ValueError):
        manager.register(label)
    with pytest.raises(ValueError):
        manager.build(request(config=label))


def test_symlink_escape_and_internal_links_rejected_on_registration_and_reads(manager, tmp_path):
    outside = Archive.create(tmp_path / "outside", EXAMPLE)
    (manager.archive_root / "escape").symlink_to(outside.root, target_is_directory=True)
    with pytest.raises(ValueError, match="Symlink"):
        manager.register("escape")
    archive = Archive.create(manager.archive_root / "safe", EXAMPLE)
    registered = manager.register("safe")
    (archive.root / "sources" / "escape").symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="symlink"):
        manager.register("safe")
    with pytest.raises(ValueError, match="symlink"):
        manager.open_archive(registered["id"])
    (manager.import_root / "linked.csv").symlink_to(manager.import_root / "ctd.csv")
    with pytest.raises(ValueError, match="Symlink"):
        manager.build(request(sources=[{"path": "linked.csv", "stream": "ctd.01.csv"}]))
    (manager.import_root / "nested").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="Symlink"):
        contained_path(manager.import_root, "nested/outside/instruments.toml")


def test_candidate_discovery_is_relative_and_includes_streams(manager, tmp_path):
    Archive.create(manager.archive_root / "existing", EXAMPLE)
    (manager.import_root / "secret").symlink_to(tmp_path, target_is_directory=True)
    (manager.import_root / "invalid.toml").write_text("invalid = true")
    candidates = manager.candidates()
    assert candidates["archives"] == [{"path": "existing", "label": "existing"}]
    assert candidates["sources"] == [{"path": "ctd.csv", "label": "ctd.csv", "size_bytes": (manager.import_root / "ctd.csv").stat().st_size}]
    assert candidates["configs"][0]["path"] == "instruments.toml"
    assert {stream["key"] for stream in candidates["configs"][0]["streams"]} >= {"ctd.01.csv"}
    assert not candidates["truncated"]


def test_real_ingestion_job_persists_and_only_registers_valid_completed_archive(manager):
    queued = manager.build(request())
    job = finish(manager, queued["id"])
    assert job["status"] == "completed", job
    assert job["record_count"] == 1 and job["completed_sources"] == job["total_sources"] == 1
    assert job["validation"]["valid"] and job["archive_id"]
    assert job["sources"][0]["status"] == "completed"
    disk = json.loads((manager.jobs_root / f'{job["id"]}.json').read_text())
    assert disk == job
    archive = manager.open_archive(job["archive_id"])
    assert archive.observations("ctd.01.temperature")[0]["value"] == 15.0
    assert archive.records()[0]["source_provenance"]["retained_path"]
    with pytest.raises(HTTPException) as collision:
        manager.build(request())
    assert collision.value.status_code == 409


def test_job_progress_and_failure_are_pollable_and_failed_archive_unregistered(manager, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    original = ArchiveWriter.append

    def fail_after_start(self, *args, **kwargs):
        entered.set()
        assert release.wait(5)
        raise RuntimeError("Synthetic source read failure")

    monkeypatch.setattr(ArchiveWriter, "append", fail_after_start)
    job = manager.build(request("failed"))
    assert entered.wait(5)
    running = manager.job(job["id"])
    assert running["status"] == "running" and running["sources"][0]["status"] == "running"
    assert manager.archives() == []
    release.set()
    final = finish(manager, job["id"])
    assert final["status"] == "failed"
    assert final["errors"] == ["Synthetic source read failure"]
    assert final["sources"][0]["status"] == "failed"
    assert final["archive_id"] is None and manager.archives() == []
    assert final["validation"] is not None
    monkeypatch.setattr(ArchiveWriter, "append", original)


def test_restart_marks_running_and_queued_jobs_interrupted(manager):
    for index, status in enumerate(("queued", "running")):
        payload = {"id": f"job{index}", "name": f"job{index}", "status": status, "errors": [], "updated_at": "old"}
        (manager.jobs_root / f"job{index}.json").write_text(json.dumps(payload))
    restored = ExplorerManager(manager.archive_root, manager.import_root, manager.state_root)
    try:
        for job in restored.list_jobs():
            assert job["status"] == "interrupted" and "not registered" in job["errors"][0]
            assert json.loads((restored.jobs_root / f'{job["id"]}.json').read_text()) == job
    finally:
        restored.close()


def test_job_inputs_are_bounded_and_validate_before_queuing(manager):
    with pytest.raises(ValueError, match="Unknown stream"):
        manager.build(request(sources=[{"path": "ctd.csv", "stream": "missing"}]))
    with pytest.raises(ValueError, match="Duplicate"):
        manager.build(request(sources=[{"path": "ctd.csv", "stream": "ctd.01.csv"}] * 2))
    with pytest.raises(ValueError):
        request(sources=[{"path": "ctd.csv", "stream": "ctd.01.csv"}] * 1001)
    with pytest.raises(ValueError):
        request(name="../escape")
    assert manager.list_jobs() == []


def test_http_registration_errors_jobs_metadata_and_cli(manager, monkeypatch):
    Archive.create(manager.archive_root / "empty", EXAMPLE)
    with TestClient(create_explorer_app(manager.archive_root, manager.import_root, manager.state_root)) as client:
        assert client.get("/explorer/archives").json() == []
        assert client.post("/explorer/archives", json={"path": "../escape"}).status_code == 422
        registered = client.post("/explorer/archives", json={"path": "empty"})
        assert registered.status_code == 201
        detail = client.get(f'/explorer/archives/{registered.json()["id"]}').json()
        assert detail["archive"]["deployment_name"] and detail["segments"] == []
        assert client.get("/explorer/archives/unknown").status_code == 404
        assert client.get("/explorer/jobs/unknown").status_code == 404
        submitted = client.post("/explorer/jobs", json=request("http-import").model_dump())
        assert submitted.status_code == 202
        job_id = submitted.json()["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = client.get(f"/explorer/jobs/{job_id}").json()
            if result["status"] not in {"queued", "running"}:
                break
            time.sleep(0.01)
        assert result["status"] == "completed", result
        assert len(client.get("/explorer/jobs").json()) == 1
    arguments = ["explorer", "--archive-root", str(manager.archive_root), "--import-root", str(manager.import_root), "--state-root", str(manager.state_root)]
    assert parser().parse_args(arguments).host == "127.0.0.1"
    captured = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: captured.update(app=app, **kwargs))
    assert main(arguments) == 0
    assert captured["host"] == "127.0.0.1" and captured["port"] == 8008
    captured["app"].state.explorer.close()


def test_failed_source_reports_durable_counts_after_batch_rollback(manager, monkeypatch):
    original = ArchiveWriter.append

    def fail_after_ingest(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("Failure before source commit")

    monkeypatch.setattr(ArchiveWriter, "append", fail_after_ingest)
    queued = manager.build(request("rolled-back"))
    job = finish(manager, queued["id"])
    assert job["status"] == "failed"
    assert job["record_count"] == job["sources"][0]["record_count"] == 0
    assert not Archive.open(manager.archive_root / "rolled-back").records()


def test_archive_listing_refreshes_live_counts_coverage_and_validation(manager):
    archive = Archive.create(manager.archive_root / "live", EXAMPLE)
    registered = manager.register("live")
    assert registered["record_count"] == 0
    with archive.writer() as writer:
        writer.ingest("ctd.01.csv", manager.import_root / "ctd.csv")
    first = manager.archives()[0]
    assert first["id"] == registered["id"] and first["deployment_id"] == registered["deployment_id"]
    assert first["record_count"] == 1 and first["sample_count"] == 3
    assert first["start_ns"] == first["end_ns"] == "1767312000000000001"
    assert first["available"] and not first["validation"]["valid"]
    assert first["validation"]["status"] == "not_checked" and first["metadata_current"]
    with archive.writer() as writer:
        writer.append("ctd.01.csv", b"2026-01-02T00:00:01.000000002Z,2000,34.5,12.25\n")
    second = manager.archives()[0]
    assert second["record_count"] == 2 and second["sample_count"] == 6
    assert second["end_ns"] == "1767312001000000002"
    assert second["size_bytes"] >= first["size_bytes"]
    next((archive.root / "revisions").glob("*.toml")).unlink()
    invalid = manager.archives()[0]
    assert invalid["id"] == registered["id"] and not invalid["validation"]["valid"]
    assert invalid["validation"]["status"] == "not_checked"
    assert not invalid["validation"]["errors"] and invalid["validation"]["warnings"]
    assert json.loads(manager.registry_file.read_text())[registered["id"]] == invalid
    checked = manager.validate(registered["id"])
    assert checked["validation"]["status"] == "checked" and not checked["validation"]["valid"]
    assert checked["validation"]["errors"]


def test_deleted_archive_listing_preserves_identity_and_other_valid_entries(manager):
    missing = Archive.create(manager.archive_root / "missing", EXAMPLE)
    registered = manager.register("missing")
    Archive.create(manager.archive_root / "healthy", EXAMPLE)
    healthy = manager.register("healthy")
    shutil.rmtree(missing.root)
    entries = {item["id"]: item for item in manager.archives()}
    unavailable = entries[registered["id"]]
    assert unavailable["path"] == registered["path"] and unavailable["name"] == registered["name"]
    assert unavailable["deployment_id"] == registered["deployment_id"]
    assert unavailable["available"] is False and unavailable["validation"]["valid"] is False
    assert "unavailable" in unavailable["validation"]["errors"][0]
    assert "last successful inspection" in unavailable["validation"]["warnings"][0]
    assert entries[healthy["id"]]["available"] and entries[healthy["id"]]["validation"]["valid"]


def test_unchanged_archive_listing_does_not_rewrite_registry(manager, monkeypatch):
    Archive.create(manager.archive_root / "stable", EXAMPLE)
    registered = manager.register("stable")
    writes = []
    monkeypatch.setattr("icyseas_telemetry.explorer_management._save", lambda *args: writes.append(args))
    assert manager.archives() == [registered]
    assert manager.archives() == [registered]
    assert writes == []


def test_grouped_configuration_job_imports_all_sources_with_per_file_framing(manager):
    from icyseas_telemetry.explorer_config import PreviewRequest, SaveRequest, probe_sources, preview_configuration, save_configuration
    folder = manager.import_root / "grouped"
    folder.mkdir()
    for chunk in range(20):
        (folder / f"chunk-{chunk:02d}.csv").write_text(("timestamp,value\n" if chunk == 0 else "\n") + f"2026-01-02T00:00:00.000000001Z,{chunk}\n")
    labels = sorted(path.relative_to(manager.import_root).as_posix() for path in folder.iterdir())
    probe = probe_sources(manager.import_root, labels)
    preview = preview_configuration(manager.import_root, PreviewRequest(deployment_name="Grouped import", streams=probe["streams"]))
    assert preview["validation"]["valid"], preview
    save_configuration(manager.import_root, SaveRequest(filename="grouped.toml", toml=preview["toml"], digest=preview["digest"], sources=preview["mappings"]))
    queued = manager.build(BuildRequest(name="grouped-import", config="grouped.toml", sources=preview["mappings"]))
    job = finish(manager, queued["id"])
    assert job["status"] == "completed", job
    assert job["completed_sources"] == job["total_sources"] == job["record_count"] == 20
    assert all(source["record_count"] == 1 and source["skip_blank_lines"] for source in job["sources"])
    archive = manager.open_archive(job["archive_id"])
    assert {row["value"] for row in archive.observations("grouped.value")} == set(range(20))
    assert all(record["parsing_status"] == "ok" for record in archive.records())


def test_unchanged_list_detail_and_restart_do_not_validate_or_scan_segments(manager, monkeypatch):
    archive = Archive.create(manager.archive_root / "cached", EXAMPLE)
    with archive.writer() as writer:
        writer.ingest("ctd.01.csv", manager.import_root / "ctd.csv")
        writer.seal()
    registered = manager.register("cached")
    calls = {"validation": 0, "segment_stats": 0}

    def forbidden_validation(*args, **kwargs):
        calls["validation"] += 1
        raise AssertionError("Ordinary navigation must not validate")

    def forbidden_stats(*args, **kwargs):
        calls["segment_stats"] += 1
        raise AssertionError("Ordinary navigation must not scan archived records")

    monkeypatch.setattr(Archive, "validate", forbidden_validation)
    monkeypatch.setattr("icyseas_telemetry.storage.segment_info", forbidden_stats)
    for _ in range(10):
        assert manager.archives() == [registered]
        assert manager.metadata(registered["id"])["record_count"] == 1
    restored = ExplorerManager(manager.archive_root, manager.import_root, manager.state_root)
    try:
        assert restored.archives() == [registered]
        assert restored.metadata(registered["id"])["validation"]["valid"]
    finally:
        restored.close()
    assert calls == {"validation": 0, "segment_stats": 0}


def test_changed_files_refresh_catalog_counts_without_automatic_validation_or_row_scans(manager, monkeypatch):
    archive = Archive.create(manager.archive_root / "live-cache", EXAMPLE)
    registered = manager.register("live-cache")
    with archive.writer() as writer:
        writer.ingest("ctd.01.csv", manager.import_root / "ctd.csv")
    monkeypatch.setattr(Archive, "validate", lambda *args: pytest.fail("Validation is explicit"))
    monkeypatch.setattr("icyseas_telemetry.storage.segment_info", lambda *args, **kwargs: pytest.fail("Use writer-published catalog counts"))
    summary = manager.archives()[0]
    assert summary["record_count"] == 1 and summary["sample_count"] == 3
    assert summary["validation"]["status"] == "not_checked"
    assert summary["validation"]["previous_valid"] is True and not summary["validation"]["valid"]
    assert manager.metadata(registered["id"])["end_ns"] == "1767312000000000001"


def test_same_size_edit_with_restored_mtime_invalidates_validation_cache(manager):
    import os
    archive = Archive.create(manager.archive_root / "same-size", EXAMPLE)
    registered = manager.register("same-size")
    marker = archive.root / "format.json"
    stamp = marker.stat()
    content = marker.read_bytes()
    marker.write_bytes(content.replace(b"compact", b"legacy ") if b"compact" in content else content.replace(b"legacy", b"LEGACY"))
    os.utime(marker, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    summary = manager.archives()[0]
    assert summary["validation"]["status"] == "not_checked"
    assert not summary["validation"]["valid"] and summary["id"] == registered["id"]


def test_legacy_registry_migrates_quickly_without_claiming_old_validation_is_current(manager, monkeypatch):
    Archive.create(manager.archive_root / "legacy-cache", EXAMPLE)
    registered = manager.register("legacy-cache")
    manager.inspections_file.unlink()
    monkeypatch.setattr(Archive, "validate", lambda *args: pytest.fail("Migration must not trigger full validation"))
    restored = ExplorerManager(manager.archive_root, manager.import_root, manager.state_root)
    try:
        result = restored.archives()[0]
        assert result["id"] == registered["id"] and result["record_count"] == 0
        assert result["validation"]["status"] == "not_checked" and not result["validation"]["valid"]
        assert result["validation"]["previous_valid"] is True
        assert restored.inspections_file.exists()
    finally:
        restored.close()


def test_cache_cannot_hide_internal_symlink_and_recovers_after_link_removal(manager, tmp_path):
    archive = Archive.create(manager.archive_root / "links", EXAMPLE)
    registered = manager.register("links")
    escape = archive.root / "sources" / "escape"
    escape.symlink_to(tmp_path, target_is_directory=True)
    unsafe = manager.archives()[0]
    assert not unsafe["available"] and unsafe["validation"]["status"] == "unavailable"
    escape.unlink()
    recovered = manager.archives()[0]
    assert recovered == registered
    assert manager.registry[registered["id"]] == registered


def test_explicit_validation_singleflight_keeps_catalog_and_jobs_responsive(manager, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    archive = Archive.create(manager.archive_root / "responsive", EXAMPLE)
    registered = manager.register("responsive")
    entered, release = threading.Event(), threading.Event()
    original = Archive.validate
    calls = []

    def slow_validation(self):
        calls.append(self.root)
        entered.set()
        assert release.wait(5)
        return original(self)

    monkeypatch.setattr(Archive, "validate", slow_validation)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(manager.validate, registered["id"])
        assert entered.wait(5)
        second = pool.submit(manager.validate, registered["id"])
        third = pool.submit(manager.validate, registered["id"])
        time.sleep(0.03)
        began = time.monotonic()
        assert manager.archives()[0]["record_count"] == 0
        assert manager.metadata(registered["id"])["record_count"] == 0
        assert manager.list_jobs() == []
        assert time.monotonic() - began < 0.5
        release.set()
        results = [future.result(timeout=5) for future in (first, second, third)]
    assert len(calls) == 1
    assert all(result["validation"]["valid"] and result["validation"]["status"] == "checked" for result in results)


def test_validation_during_archive_change_does_not_claim_current_files_are_valid(manager, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    archive = Archive.create(manager.archive_root / "changing", EXAMPLE)
    registered = manager.register("changing")
    entered, release = threading.Event(), threading.Event()
    original = Archive.validate

    def blocked(self):
        entered.set()
        assert release.wait(5)
        return original(self)

    monkeypatch.setattr(Archive, "validate", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(manager.validate, registered["id"])
        assert entered.wait(5)
        with archive.writer() as writer:
            writer.ingest("ctd.01.csv", manager.import_root / "ctd.csv")
        release.set()
        result = future.result(timeout=5)
    assert result["record_count"] == 1
    assert not result["validation"]["valid"] and result["validation"]["status"] == "not_checked"
    assert any("changed while validation" in warning for warning in result["validation"]["warnings"])


def test_successful_import_does_not_validate_the_same_archive_twice(manager, monkeypatch):
    calls = []
    original = Archive.validate

    def counted(self):
        calls.append(self.root)
        return original(self)

    monkeypatch.setattr(Archive, "validate", counted)
    queued = manager.build(request("single-validation"))
    job = finish(manager, queued["id"])
    assert job["status"] == "completed", job
    assert len(calls) == 1
    assert manager.archives()[0]["validation"]["valid"]


def publisher_fixture(root):
    from icyseas_telemetry.dpi_registry import PUBLISHERS
    source = root / "cruise" / "publishers"
    publisher = source / "CTD 1 Publisher"
    publisher.mkdir(parents=True)
    original = publisher / "ctd.csv"
    original.write_bytes(PUBLISHERS[publisher.name].header.encode() + b"\r\n" +
                         b"3740446904.66475105,12,34,10,9,33,1450\r\n")
    ancillary = source / "Basler Camera"
    ancillary.mkdir()
    (ancillary / "events.csv").write_bytes(b"*** START LOGGER *** diagnostic bytes")
    return source, original


def test_publisher_preflight_build_and_separate_verification_results(manager):
    _, original = publisher_fixture(manager.import_root)
    report = manager.publisher_preflight(PublisherPreflightRequest(path="cruise/publishers", time_reference="labview-system"))
    assert report["ready"] and report["time_reference"] == "labview-system"
    assert "source_root" not in report and "configuration" not in report
    assert report["totals"]["records"] == 1 and report["totals"]["ancillary_files"] == 1
    queued = manager.build_publishers(PublisherBuildRequest(name="publisher-archive", preflight_id=report["id"]))
    job = finish(manager, queued["id"])
    assert job["status"] == "completed", job
    assert job["record_count"] == job["total_sources"] == job["completed_sources"] == 1
    assert job["validation"]["valid"] and job["reconciliation"]["passed"]
    assert job["scientific_acceptance"] == "not_evaluated" and job["gps_correction_applied"] is False
    assert job["import_result"]["parsed_records"] == 1 and job["import_result"]["rejected_records"] == 0
    archive = manager.open_archive(job["archive_id"])
    assert archive.records()[0]["native_payload"] in original.read_bytes()
    assert archive.config.archive.version == "0.2.0"
    assert len(list((archive.root / "sources").iterdir())) == 2


def test_publisher_preflight_blockers_and_stale_input_never_register(manager):
    source, original = publisher_fixture(manager.import_root)
    unknown = source / "Unknown Publisher"
    unknown.mkdir()
    (unknown / "data.csv").write_text("Time,x\n3740446904.66475105,1\n")
    blocked = manager.publisher_preflight(PublisherPreflightRequest(path="cruise/publishers"))
    assert not blocked["ready"]
    with pytest.raises(HTTPException) as failure:
        manager.build_publishers(PublisherBuildRequest(name="blocked", preflight_id=blocked["id"]))
    assert failure.value.status_code == 422 and not manager.list_jobs()
    shutil.rmtree(unknown)
    ready = manager.publisher_preflight(PublisherPreflightRequest(path="cruise/publishers"))
    original.write_bytes(original.read_bytes().replace(b",12,", b",13,"))
    queued = manager.build_publishers(PublisherBuildRequest(name="stale", preflight_id=ready["id"]))
    job = finish(manager, queued["id"])
    assert job["status"] == "failed" and not job["archive_id"]
    assert "Source changed" in job["errors"][0]
    assert manager.archives() == []


def test_publisher_api_path_confinement_and_real_job(tmp_path):
    app = create_explorer_app(tmp_path / "archives", tmp_path / "imports", tmp_path / "state")
    publisher_fixture(app.state.explorer.import_root)
    with TestClient(app) as client:
        for path in ["../publishers", "/etc", "cruise/../publishers"]:
            assert client.post("/explorer/publishers/preflight", json={"path": path}).status_code == 422
        response = client.post("/explorer/publishers/preflight", json={"path": "cruise/publishers", "time_reference": "labview-system"})
        assert response.status_code == 200 and response.json()["ready"]
        submitted = client.post("/explorer/publishers/jobs", json={"name": "api-publishers", "preflight_id": response.json()["id"]})
        assert submitted.status_code == 202
        job = finish(app.state.explorer, submitted.json()["id"])
        assert job["status"] == "completed" and job["reconciliation"]["passed"]


def test_selected_publisher_root_itself_can_be_preflighted_and_built(manager):
    source, original = publisher_fixture(manager.import_root)
    manager.import_root = source
    before = original.read_bytes()
    result = manager.publisher_preflight(PublisherPreflightRequest(path=".", time_reference="labview-system"))
    assert result["ready"] and result["path"] == "."
    queued = manager.build_publishers(PublisherBuildRequest(name="selected-root", preflight_id=result["id"]))
    job = finish(manager, queued["id"])
    assert job["status"] == "completed", job
    assert job["reconciliation"]["passed"] and job["record_count"] == 1
    assert original.read_bytes() == before


def test_publisher_preflight_from_a_previous_source_root_cannot_be_reused(manager, tmp_path):
    source, _ = publisher_fixture(manager.import_root)
    manager.import_root = source
    result = manager.publisher_preflight(PublisherPreflightRequest(path=".", time_reference="labview-system"))
    alternate = tmp_path / "another drive with identical files"
    shutil.copytree(source, alternate)
    manager.import_root = alternate
    with pytest.raises(ValueError, match="Source folder changed"):
        manager.build_publishers(PublisherBuildRequest(name="stale-root", preflight_id=result["id"]))
    assert not (manager.archive_root / "stale-root").exists()
