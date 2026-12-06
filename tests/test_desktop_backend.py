"""Private desktop authentication and lifecycle retain the normal TAS engine."""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry.desktop_backend import DesktopExplorer, _initialization
from icyseas_telemetry.explorer_workspace import LocalWorkspace


@pytest.fixture
def desktop(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<!doctype html><title>TAS Desktop</title>")
    (assets / "app.js").write_text("console.log('app')")
    workspace = LocalWorkspace(tmp_path / "workspace")
    token = secrets.token_hex(32)
    app = DesktopExplorer(workspace, assets, authority="127.0.0.1:5573", token=token)
    with TestClient(app, base_url="http://127.0.0.1:5573") as client:
        yield workspace, client, token


def test_assets_health_and_api_require_authentication(desktop):
    _, client, token = desktop
    for path in ("/", "/app.js", "/api/tas/workspace/health", "/openapi.json", "/__desktop__/status"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"authorization": "Bearer " + token}).status_code == 200
    protected = client.get("/", headers={"authorization": "Bearer " + token})
    assert "frame-src 'none'" in protected.headers["content-security-policy"]
    assert "unsafe-eval" not in protected.headers["content-security-policy"]
    assert client.get("/docs", headers={"authorization": "Bearer " + token}).status_code == 404
    assert client.get("/api/tas/workspace", headers={"authorization": "Bearer " + token}).json()["can_choose_folders"]


def test_one_use_bootstrap_commits_origin_and_sets_strict_cookie(desktop):
    _, client, token = desktop
    # Native navigation comes from Tauri's startup asset origin.
    opened = client.get("/__desktop__/session", params={"token": token},
                        headers={"sec-fetch-site": "cross-site", "origin": "tauri://localhost"})
    assert opened.status_code == 200
    assert 'window.location.replace("/")' in opened.text
    assert "httponly" in opened.headers["set-cookie"].lower()
    assert "samesite=strict" in opened.headers["set-cookie"].lower()
    assert opened.headers["referrer-policy"] == "no-referrer"
    assert token not in opened.text
    assert client.get("/").status_code == 200
    assert client.get("/__desktop__/session", params={"token": token}).status_code == 403
    assert client.get("/__desktop__/status", headers={"origin": "https://other.example"}).status_code == 403


def test_native_folder_update_requires_bearer_and_keeps_source_data_in_place(desktop, tmp_path):
    workspace, client, token = desktop
    source = tmp_path / "source logs — 氷"
    source.mkdir()
    original = source / "sensor.csv"
    original.write_text("timestamp,value\n2026-01-01T00:00:00Z,1\n")
    client.get("/__desktop__/session", params={"token": token})
    request = {"kind": "imports", "path": str(source)}
    assert client.post("/__desktop__/workspace/folder", json=request).status_code == 403
    changed = client.post("/__desktop__/workspace/folder", json=request, headers={"authorization": "Bearer " + token})
    assert changed.status_code == 200, changed.text
    assert changed.json()["import_root"] == str(source)
    assert workspace.manager.import_root == source
    assert original.read_text().endswith(",1\n")
    assert client.get("/__desktop__/status", headers={"authorization": "Bearer " + token}).json()["active_imports"] == 0


@pytest.mark.parametrize("path", ["relative-folder", "/does-not-exist"])
def test_bad_native_folder_choices_do_not_change_settings(desktop, path):
    workspace, client, token = desktop
    before = workspace.settings_file.read_bytes()
    response = client.post("/__desktop__/workspace/folder", json={"kind": "imports", "path": path},
                           headers={"authorization": "Bearer " + token})
    assert response.status_code == 422
    assert workspace.settings_file.read_bytes() == before


def test_initialization_errors_never_echo_credentials():
    import io
    with pytest.raises(ValueError):
        _initialization(io.StringIO(json.dumps({"protocol_version": 9, "token": "secret"}) + "\n"))
    assert _initialization(io.StringIO(json.dumps({"protocol_version": 1, "token": "a" * 64}) + "\n"))["token"] == "a" * 64


@pytest.mark.parametrize("how", ["command", "eof"])
def test_service_readiness_shutdown_and_parent_eof(tmp_path, how):
    token = secrets.token_hex(32)
    process = subprocess.Popen([sys.executable, "-m", "icyseas_telemetry.desktop_backend"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        process.stdin.write(json.dumps({"protocol_version": 1, "token": token, "workspace": str(tmp_path / "workspace — 氷")}, ensure_ascii=False) + "\n")
        process.stdin.flush()
        # The service emits a bounded protocol line only after the socket and
        # app lifespan are ready. A timeout below bounds failure cleanup.
        import queue
        received = queue.Queue()
        threading.Thread(target=lambda: received.put(process.stdout.readline()), daemon=True).start()
        line = received.get(timeout=15)
        ready = json.loads(line)
        assert ready["event"] == "ready", ready
        assert token not in line and ready["url"].startswith("http://127.0.0.1:")
        url = ready["url"]
        with pytest.raises(HTTPError) as unauthenticated:
            urlopen(url + "/api/tas/workspace", timeout=5)
        assert unauthenticated.value.code == 401
        with urlopen(Request(url + "/__desktop__/status", headers={"authorization": "Bearer " + token}), timeout=5) as result:
            assert json.load(result)["active_imports"] == 0
        if how == "command":
            process.stdin.write('{"command":"shutdown"}\n')
            process.stdin.flush()
        else:
            process.stdin.close()
        process.wait(timeout=15)
        assert process.returncode == 0
        assert token not in process.stdout.read() + process.stderr.read()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
