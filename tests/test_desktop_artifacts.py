"""Release collection excludes stale artifacts and keeps Apple credentials private."""
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import subprocess

import pytest


spec = importlib.util.spec_from_file_location(
    "desktop_artifacts", Path(__file__).parents[1] / "scripts/collect_desktop_artifacts.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


@pytest.mark.parametrize("target,name,expected", [
    ("aarch64-apple-darwin", "dmg/IAS Explorer_0.2.0_aarch64.dmg", True),
    ("aarch64-apple-darwin", "dmg/IAS Explorer_0.1.0_aarch64.dmg", False),
    ("aarch64-apple-darwin", "dmg/IAS Explorer_0.2.0_x64.dmg", False),
    ("aarch64-apple-darwin", "dmg/Other Tool_0.2.0_aarch64.dmg", False),
    ("aarch64-apple-darwin", "dmg/IAS Explorer_0.2.0-beta1_aarch64.dmg", False),
    ("aarch64-apple-darwin", "dmg/rw.tmp.IAS Explorer_0.2.0_aarch64.dmg", False),
    ("aarch64-apple-darwin", "rw.tmp/dmg/IAS Explorer_0.2.0_aarch64.dmg", False),
    ("x86_64-pc-windows-msvc", "nsis/IAS Explorer_0.2.0_x64-setup.exe", True),
    ("x86_64-pc-windows-msvc", "nsis/IAS Explorer_0.2.0_arm64-setup.exe", False),
    ("x86_64-pc-windows-msvc", "msi/IAS Explorer_0.2.0_x64_en-US.msi", True),
    ("x86_64-unknown-linux-gnu", "deb/ias-explorer_0.2.0_amd64.deb", True),
    ("x86_64-unknown-linux-gnu", "deb/ias-explorer-desktop_0.2.0_amd64.deb", True),
    ("x86_64-unknown-linux-gnu", "appimage/IAS Explorer_0.2.0_amd64.AppImage", True),
    ("x86_64-unknown-linux-gnu", "rpm/ias-explorer-0.2.0-1.x86_64.rpm", True),
])
def test_installer_name_filters_product_version_architecture_and_temporary_paths(tmp_path, target, name, expected):
    bundle = tmp_path / "bundle"
    path = bundle / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"installer")
    assert collector.installer_matches(path, bundle, target=target, product="IAS Explorer",
        package="ias-explorer-desktop", version="0.2.0") is expected


def test_relative_cargo_directory_is_relative_to_repository_not_current_directory(tmp_path, monkeypatch):
    root = tmp_path / "repository"
    root.mkdir()
    monkeypatch.setattr(collector, "ROOT", root)
    monkeypatch.setenv("CARGO_TARGET_DIR", ".desktop-build/cargo")
    monkeypatch.chdir(tmp_path)
    assert collector.target_directory() == root / ".desktop-build/cargo"


def test_notary_failure_does_not_include_secret_command_or_captured_output(monkeypatch):
    monkeypatch.delenv("APPLE_API_KEY_PATH", raising=False)
    monkeypatch.setenv("APPLE_ID", "operator@example.test")
    monkeypatch.setenv("APPLE_PASSWORD", "private-app-password")
    monkeypatch.setenv("APPLE_TEAM_ID", "TEAMID")

    def failed(command, **kwargs):
        assert kwargs["capture_output"] and kwargs["text"]
        assert command[command.index("--password") + 1] == "private-app-password"
        raise subprocess.TimeoutExpired(command, timeout=1800, output="private-app-password")

    monkeypatch.setattr(collector.subprocess, "run", failed)
    with pytest.raises(RuntimeError) as error:
        collector.notarize_installer(Path("test.dmg"))
    assert "private-app-password" not in str(error.value)
    assert "operator@example.test" not in str(error.value)


def test_notary_acceptance_precedes_stapling_and_rejection_is_not_a_release(monkeypatch):
    monkeypatch.setenv("APPLE_API_KEY_PATH", "/temporary/notarization.p8")
    monkeypatch.setenv("APPLE_API_KEY", "KEYID")
    monkeypatch.setenv("APPLE_API_ISSUER", "ISSUER")
    calls = []

    def accepted(command, **kwargs):
        calls.append(command)
        if "notarytool" in command:
            return subprocess.CompletedProcess(command, 0, json.dumps({"status": "Accepted",
                "id": "12345678-1234-1234-1234-123456789abc"}), "")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(collector.subprocess, "run", accepted)
    result = collector.notarize_installer(Path("IAS Explorer_0.2.0_aarch64.dmg"))
    assert result["status"] == "Accepted"
    assert calls[0][1:3] == ["notarytool", "submit"]
    assert calls[0][4:10] == ["--key", "/temporary/notarization.p8", "--key-id", "KEYID", "--issuer", "ISSUER"]
    assert calls[1][1:3] == ["stapler", "staple"]
    calls.clear()
    monkeypatch.setattr(collector.subprocess, "run", lambda command, **kwargs:
                        subprocess.CompletedProcess(command, 0, '{"status":"Invalid"}', ""))
    with pytest.raises(RuntimeError, match="not accepted"):
        collector.notarize_installer(Path("test.dmg"))


def fixture_bundle(tmp_path, monkeypatch):
    root = tmp_path / "repository"
    manifest = root / "desktop/runtime/backend/backend-build.json"
    manifest.parent.mkdir(parents=True)
    backend = {"target": "aarch64-apple-darwin", "version": "0.2.0", "source_files": {"module": "current"}}
    manifest.write_text(json.dumps(backend))
    (root / "desktop/tauri.conf.json").write_text(json.dumps({"productName": "IAS Explorer", "version": "0.2.0", "identifier": "org.icyseas.iasexplorer"}))
    (root / "desktop/Cargo.toml").write_text('[package]\nname="ias-explorer-desktop"\n')
    bundle = root / "desktop/target/release/bundle"
    app = bundle / "macos/IAS Explorer.app"
    (app / "Contents/Resources/backend").mkdir(parents=True)
    (app / "Contents/Resources/backend/backend-build.json").write_text(json.dumps(backend))
    (app / "Contents/MacOS").mkdir()
    (app / "Contents/MacOS/ias-explorer-desktop").write_bytes(b"executable")
    with (app / "Contents/Info.plist").open("wb") as output:
        plistlib.dump({"CFBundleIdentifier": "org.icyseas.iasexplorer", "CFBundleShortVersionString": "0.2.0",
                      "CFBundleExecutable": "ias-explorer-desktop"}, output)
    installer = bundle / "dmg/IAS Explorer_0.2.0_aarch64.dmg"
    installer.parent.mkdir()
    installer.write_bytes(b"installer")
    os.utime(installer, ns=(manifest.stat().st_mtime_ns + 1000000000,) * 2)
    monkeypatch.setattr(collector, "ROOT", root)
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)
    return root, app, installer


def test_notarized_validation_checks_both_app_and_dmg_and_replaces_managed_output(tmp_path, monkeypatch):
    root, app, installer = fixture_bundle(tmp_path, monkeypatch)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        stdout = "arm64" if command[0] == "lipo" else "commit" if command[:2] == ["git", "rev-parse"] else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(collector.subprocess, "run", run)
    output = root / "collected"
    output.mkdir()
    (output / "bundle-manifest.json").write_text(json.dumps({"application": "IAS Explorer", "target": "aarch64-apple-darwin"}))
    (output / "stale-installer.dmg").write_bytes(b"stale")
    collector.collect("aarch64-apple-darwin", output, notarized=True)
    assert ["codesign", "--verify", f"-R={collector.DEVELOPER_ID_REQUIREMENT}", str(app)] in calls
    assert ["codesign", "--verify", "--strict", f"-R={collector.DEVELOPER_ID_REQUIREMENT}", str(installer)] in calls
    assert ["xcrun", "stapler", "validate", str(app)] in calls
    assert ["xcrun", "stapler", "validate", str(installer)] in calls
    assert not (output / "stale-installer.dmg").exists()
    assert (output / installer.name).read_bytes() == b"installer"
    assert json.loads((output / "bundle-manifest.json").read_text())["notarized"]


def test_stale_installer_is_refused_before_signing_or_collection(tmp_path, monkeypatch):
    root, _, installer = fixture_bundle(tmp_path, monkeypatch)
    marker = root / "desktop/runtime/backend/backend-build.json"
    os.utime(installer, ns=(marker.stat().st_mtime_ns - 1000000000,) * 2)
    monkeypatch.setattr(collector.subprocess, "run", lambda *args, **kwargs: pytest.fail("Do not inspect or sign stale artifacts"))
    with pytest.raises(ValueError, match="predates"):
        collector.collect("aarch64-apple-darwin", root / "collected")
