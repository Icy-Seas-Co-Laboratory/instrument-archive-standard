"""Checkout bootstrap must avoid stale builds and destructive environment repair."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "explorer_bootstrap", Path(__file__).parents[1] / "scripts/launch_explorer.py",
)
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


def prepared_build(tmp_path):
    frontend = tmp_path / "explorer"
    (frontend / "src").mkdir(parents=True)
    (frontend / "src/example.svelte").write_text("example")
    (frontend / "package.json").write_text("{}")
    (frontend / "package-lock.json").write_text("{}")
    output = tmp_path / "src/icyseas_telemetry/explorer_static"
    output.mkdir(parents=True)
    (output / "index.html").write_text("<html>Example</html>")
    manifest = {
        "schema_version": 1, "application": "tas-explorer",
        "source_files": bootstrap.source_files(tmp_path),
        "assets": {"index.html": hashlib.sha256((output / "index.html").read_bytes()).hexdigest()},
    }
    (output / "build-manifest.json").write_text(json.dumps(manifest))
    return frontend, output


def test_new_source_or_tampered_asset_requires_rebuild(tmp_path):
    frontend, output = prepared_build(tmp_path)
    assert bootstrap.local_build_current(tmp_path)
    added = frontend / "src/added.svelte"
    added.write_text("new page")
    assert not bootstrap.local_build_current(tmp_path)
    added.unlink()
    assert bootstrap.local_build_current(tmp_path)
    (output / "index.html").write_text("tampered")
    assert not bootstrap.local_build_current(tmp_path)


def test_build_manifest_cannot_claim_an_asset_outside_app(tmp_path):
    _, output = prepared_build(tmp_path)
    manifest_path = output / "build-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    outside = output.parent / "outside.txt"
    outside.write_text("outside")
    manifest["assets"]["../outside.txt"] = hashlib.sha256(outside.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    assert not bootstrap.local_build_current(tmp_path)


def test_existing_broken_environment_is_left_unchanged(tmp_path, monkeypatch):
    environment = tmp_path / ".venv"
    environment.mkdir()
    marker = environment / "personal.txt"
    marker.write_text("leave this alone")
    monkeypatch.setattr(bootstrap, "run", lambda *args, **kwargs: pytest.fail("Do not repair or overwrite an existing environment"))
    with pytest.raises(bootstrap.SetupError, match="left it unchanged"):
        bootstrap.environment_python(tmp_path)
    assert marker.read_text() == "leave this alone"


def test_current_build_needs_no_node_or_npm(tmp_path, monkeypatch):
    prepared_build(tmp_path)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *args: pytest.fail("No Node runtime is needed for a current app"))
    bootstrap.build_interface(tmp_path)


def test_bootstrap_runtime_arguments_preserve_spaces(tmp_path, monkeypatch):
    calls = []
    python = tmp_path / ".venv/bin/python"
    monkeypatch.setattr(bootstrap, "ROOT", tmp_path)
    monkeypatch.setattr(bootstrap, "ensure_supported_python", lambda: None)
    monkeypatch.setattr(bootstrap, "environment_python", lambda root: python)
    monkeypatch.setattr(bootstrap, "ensure_dependencies", lambda *args: None)
    monkeypatch.setattr(bootstrap, "build_interface", lambda *args: None)
    monkeypatch.setattr(bootstrap, "run", lambda args, **kwargs: calls.append(args))
    assert bootstrap.main(["--workspace", str(tmp_path / "Cruise Data"), "--no-browser"]) == 0
    assert calls == [[python, "-c", "from icyseas_telemetry.cli import main; raise SystemExit(main())", "open",
                      "--workspace", str(tmp_path / "Cruise Data"), "--no-browser"]]
