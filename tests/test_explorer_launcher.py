"""Exercise the one-process app, local boundaries, and persistent folder choices."""
from __future__ import annotations

import json
from pathlib import Path
import socket
import subprocess

from fastapi.testclient import TestClient
import pytest

from icyseas_ias import Archive
from icyseas_ias.cli import main, parser
from icyseas_ias.explorer_launcher import LocalExplorer, listening_socket, workspace_lock
from icyseas_ias.explorer_workspace import LocalWorkspace, choose_folder


CONFIG = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"


@pytest.fixture
def local(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<!doctype html><title>Local IAS</title>")
    (assets / "app.js").write_text("console.log('app')")
    monkeypatch.setattr("icyseas_ias.explorer_workspace.folder_picker_available", lambda: True)
    workspace = LocalWorkspace(tmp_path / "workspace")
    app = LocalExplorer(workspace, assets, authority="127.0.0.1:5573")
    with TestClient(app, base_url="http://127.0.0.1:5573") as client:
        yield workspace, client


def test_local_app_routes_and_no_spa_fallback_for_missing_api(local):
    workspace, client = local
    for path in ("/", "/help", "/ingestion", "/archives/abc", "/archives/abc/settings", "/archives/abc/settings/"):
        result = client.get(path)
        assert result.status_code == 200 and "Local IAS" in result.text
        assert result.headers["cache-control"] == "no-cache"
    assert client.get("/app.js").status_code == 200
    assert client.get("/missing.js").status_code == 404
    assert client.get("/api/ias/unknown").status_code == 404
    assert client.get("/api/ias/workspace/unknown").status_code == 404
    assert client.get("/explorer/archives").json() == []
    assert client.get("/api/ias/archives").json() == []
    # Existing TAS clients share the same guarded API and persisted state.
    assert client.get("/api/tas/archives").json() == []
    assert client.get("/api/tas/workspace").json() == client.get("/api/ias/workspace").json()
    assert client.get("/api/tas/unknown").status_code == 404
    info = client.get("/api/ias/workspace").json()
    assert info["archive_root"] == str(workspace.root / "archives")
    assert info["local_launcher"] and info["can_choose_folders"]
    assert workspace.active_requests == 0


@pytest.mark.parametrize("headers, status", [
    ({"host": "another-site.example"}, 400),
    ({"origin": "http://another-site.example"}, 403),
    ({"origin": "null"}, 403),
    ({"origin": "http://127.0.0.1:5574"}, 403),
    ({"sec-fetch-site": "cross-site"}, 403),
])
def test_foreign_browser_requests_cannot_modify_local_files(local, headers, status):
    workspace, client = local
    response = client.post("/api/ias/workspace/demo", headers=headers)
    assert response.status_code == status
    assert not list(workspace.archive_root.iterdir())


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_request_limit_counts_streamed_body_without_content_length(local, method):
    _, client = local
    result = client.request(method, "/api/ias/workspace/demo", content=iter([b"x" * 40000, b"y" * 40000]))
    assert result.status_code == 413


def test_folder_switch_waits_for_a_request_still_sending_its_body(local, tmp_path, monkeypatch):
    import anyio
    workspace, client = local
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: other)

    async def exercise():
        started, release = anyio.Event(), anyio.Event()

        async def slow_receive():
            started.set()
            await release.wait()
            return {"type": "http.request", "body": b"{}", "more_body": False}

        scope = {"type": "http", "asgi": {"version": "3.0"}, "method": "POST",
                 "scheme": "http", "http_version": "1.1", "root_path": "", "query_string": b"",
                 "path": "/api/ias/jobs", "raw_path": b"/api/ias/jobs",
                 "headers": [(b"host", b"127.0.0.1:5573"), (b"content-type", b"application/json")],
                 "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 5573)}

        async def discard(message):
            pass

        async with anyio.create_task_group() as group:
            group.start_soon(client.app, scope, slow_receive, discard)
            await started.wait()
            assert workspace.active_requests == 1
            messages = []

            async def chosen_body():
                return {"type": "http.request", "body": b'{"kind":"imports"}', "more_body": False}

            async def collect(message):
                messages.append(message)

            await client.app({**scope, "path": "/api/ias/workspace/choose-folder"}, chosen_body, collect)
            assert messages[0]["status"] == 409
            release.set()
        assert workspace.active_requests == 0
        assert workspace.import_root != other

    anyio.run(exercise)


def test_sample_data_retains_colliding_user_folder_and_is_reused(local):
    workspace, client = local
    original = workspace.archive_root / "sample-data"
    original.mkdir()
    (original / "keep.txt").write_text("original")
    response = client.post("/api/ias/workspace/demo", headers={"origin": "http://127.0.0.1:5573"})
    assert response.status_code == 201, response.text
    sample = response.json()
    assert sample["path"] == "sample-data-2" and sample["validation"]["valid"]
    assert sample["record_count"] > 0
    assert client.post("/api/ias/workspace/demo").json()["id"] == sample["id"]
    assert (original / "keep.txt").read_text() == "original"
    assert len(client.get("/api/ias/archives").json()) == 1


def test_sample_name_respects_queued_import_reservation(local):
    workspace, client = local
    workspace.manager.jobs["reserved"] = {"name": "sample-data", "status": "queued"}
    try:
        result = client.post("/api/ias/workspace/demo")
        assert result.status_code == 201
        assert result.json()["path"] == "sample-data-2"
        assert not (workspace.archive_root / "sample-data").exists()
    finally:
        workspace.manager.jobs.clear()


def test_archive_catalogs_are_bound_to_root_and_restored(local, tmp_path, monkeypatch):
    workspace, client = local
    root1 = workspace.archive_root
    root2 = tmp_path / "other archives"
    first = Archive.create(root1 / "shared-name", CONFIG)
    root2.mkdir()
    second = Archive.create(root2 / "shared-name", CONFIG)
    registered = client.post("/api/ias/archives", json={"path": "shared-name"}).json()
    assert registered["deployment_id"] == first.config.archive.deployment_uuid.__str__()
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: root2)
    changed = client.post("/api/ias/workspace/choose-folder", json={"kind": "archives"})
    assert changed.status_code == 200, changed.text
    assert client.get("/api/ias/archives").json() == []
    # Existing TAS clients share the same guarded API and persisted state.
    assert client.get("/api/tas/archives").json() == []
    assert client.get("/api/tas/workspace").json() == client.get("/api/ias/workspace").json()
    assert client.get("/api/tas/unknown").status_code == 404
    assert client.get(f"/api/ias/archives/{registered['id']}/metadata").status_code == 404
    other = client.post("/api/ias/archives", json={"path": "shared-name"}).json()
    assert other["id"] != registered["id"]
    assert other["deployment_id"] == str(second.config.archive.deployment_uuid)
    assert LocalWorkspace(workspace.root).archive_root == root2
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: root1)
    assert client.post("/api/ias/workspace/choose-folder", json={"kind": "archives"}).status_code == 200
    assert client.get("/api/ias/archives").json()[0]["id"] == registered["id"]


def test_changed_import_root_is_used_by_configuration_builder(local, tmp_path, monkeypatch):
    workspace, client = local
    source = tmp_path / "actual source files"
    source.mkdir()
    (source / "sensor.csv").write_text("timestamp,value\n2026-01-02T00:00:00Z,10\n")
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: source)
    assert client.post("/api/ias/workspace/choose-folder", json={"kind": "imports"}).status_code == 200
    assert workspace.manager.import_root == source
    result = client.post("/api/ias/configurations/probe", json={"sources": ["sensor.csv"]})
    assert result.status_code == 200, result.text
    assert "sensor.csv" in result.text
    assert LocalWorkspace(workspace.root).import_root == source


def test_import_history_and_name_reservations_follow_archive_folder(local, tmp_path, monkeypatch):
    workspace, client = local
    root1 = workspace.archive_root
    job = {"id": "old-job", "name": "cruise", "status": "completed", "archive_id": "old-id"}
    workspace.manager.jobs[job["id"]] = job
    workspace.manager._persist(job)
    root2 = tmp_path / "other archives"
    root2.mkdir()
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: root2)
    assert client.post("/api/ias/workspace/choose-folder", json={"kind": "archives"}).status_code == 200
    assert client.get("/api/ias/jobs").json() == []
    assert not any(item["name"] == "cruise" for item in workspace.manager.jobs.values())
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: root1)
    assert client.post("/api/ias/workspace/choose-folder", json={"kind": "archives"}).status_code == 200
    restored = client.get("/api/ias/jobs").json()
    assert len(restored) == 1 and restored[0]["id"] == job["id"]


def test_folder_cancellation_keeps_settings_and_active_operations_block_changes(local, tmp_path, monkeypatch):
    workspace, client = local
    before = workspace.settings_file.read_bytes()
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: None)
    result = client.post("/api/ias/workspace/choose-folder", json={"kind": "imports"})
    assert result.json()["cancelled"]
    assert workspace.settings_file.read_bytes() == before
    source = tmp_path / "other"
    source.mkdir()
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: source)
    workspace.active_requests = 1
    assert client.post("/api/ias/workspace/choose-folder", json={"kind": "imports"}).status_code == 409
    workspace.active_requests = 0
    workspace.manager.jobs["active"] = {"status": "running"}
    assert not client.get("/api/ias/workspace").json()["can_change_roots"]
    assert client.post("/api/ias/workspace/choose-folder", json={"kind": "imports"}).status_code == 409
    workspace.manager.jobs.clear()
    assert workspace.settings_file.read_bytes() == before


def test_native_picker_uses_parent_when_single_archive_selected(tmp_path, monkeypatch):
    archive = tmp_path / "archive with spaces"
    archive.mkdir()
    (archive / "instruments.toml").write_text("configuration marker")
    monkeypatch.setattr("icyseas_ias.explorer_workspace.sys.platform", "darwin")
    monkeypatch.setattr("icyseas_ias.explorer_workspace.subprocess.run",
                        lambda *a, **kw: subprocess.CompletedProcess(a, 0, str(archive) + "\n", ""))
    assert choose_folder("archives") == tmp_path
    assert choose_folder("imports") == archive


def test_default_port_conflict_falls_back_and_explicit_port_fails():
    with socket.socket() as occupied:
        try:
            occupied.bind(("127.0.0.1", 5573))
        except OSError:
            pass  # A real local application already owns it.
        else:
            occupied.listen()
        with listening_socket(None) as chosen:
            assert chosen.getsockname()[1] != 5573
    with listening_socket(0) as occupied:
        with pytest.raises(ValueError, match="--port 0"):
            listening_socket(occupied.getsockname()[1])


def test_workspace_lock_has_one_owner_and_is_reusable(tmp_path):
    path = tmp_path / "launcher.lock"
    with workspace_lock(path) as owned:
        assert owned
        with workspace_lock(path) as contender:
            assert not contender
    with workspace_lock(path) as recovered:
        assert recovered


def test_open_command_defaults_and_missing_build_message(monkeypatch, capsys):
    options = parser().parse_args(["open"])
    assert options.workspace is None and options.port is None and not options.no_browser
    monkeypatch.setattr("icyseas_ias.explorer_launcher.static_directory", lambda: (_ for _ in ()).throw(ValueError("Build the browser app first")))
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        assert main(["open", "--workspace", directory, "--no-browser"]) == 1
    assert "Build the browser app first" in capsys.readouterr().err


def test_any_selected_local_source_folder_drives_preview_and_import(local, tmp_path, monkeypatch):
    from test_explorer_management import finish
    workspace, client = local
    original_root = workspace.import_root
    external = tmp_path / "separate drive" / "Cruise logs"
    external.mkdir(parents=True)
    source = external / "sensor.csv"
    data = b"timestamp,value\n2026-01-02T00:00:00.000000001Z,17.5\n"
    source.write_bytes(data)
    monkeypatch.setattr("icyseas_ias.explorer_workspace.choose_folder", lambda kind: external)
    changed = client.post('/api/ias/workspace/choose-folder', json={'kind': 'imports'})
    assert changed.status_code == 200, changed.text
    assert changed.json()['import_root'] == str(external)
    probe = client.post('/api/ias/configurations/probe', json={'sources': ['sensor.csv']})
    assert probe.status_code == 200, probe.text
    preview = client.post('/api/ias/configurations/preview', json={
        'deployment_name': 'External source folder', 'platform_name': 'Ship',
        'filename': 'external.toml', 'streams': probe.json()['streams']})
    assert preview.status_code == 200 and preview.json()['validation']['valid'], preview.text
    result = preview.json()
    saved = client.post('/api/ias/configurations', json={
        'filename': 'external.toml', 'toml': result['toml'], 'digest': result['digest'], 'sources': result['mappings']})
    assert saved.status_code in (200, 201), saved.text
    queued = client.post('/api/ias/jobs', json={'name': 'external-logs', 'config': saved.json()['path'], 'sources': result['mappings']})
    assert queued.status_code == 202, queued.text
    job = finish(workspace.manager, queued.json()['id'])
    assert job['status'] == 'completed' and job['record_count'] == 1, job
    assert job['import_root'] == str(external)
    assert source.read_bytes() == data
    assert not (original_root / 'sensor.csv').exists()
    assert LocalWorkspace(workspace.root).import_root == external
