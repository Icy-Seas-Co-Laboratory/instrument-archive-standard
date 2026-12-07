"""Collect native installers and hashes without publishing a release."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DEVELOPER_ID_REQUIREMENT = "anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def target_directory():
    parent = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "desktop/target")).expanduser()
    return (ROOT / parent).resolve() if not parent.is_absolute() else parent.resolve()


def installer_matches(path, bundle, *, target, product, package, version):
    """Match Tauri's native filenames, not every executable below bundle/."""
    architecture, platform = target.split("-", 1)
    if platform == "apple-darwin":
        formats = {".dmg": "dmg"}
        aliases = {"arm64", "aarch64"} if architecture == "aarch64" else {"x64", "x86_64", "amd64"}
    elif platform == "pc-windows-msvc":
        formats = {".exe": "nsis", ".msi": "msi"}
        aliases = {"arm64", "aarch64"} if architecture == "aarch64" else {"x64", "x86_64", "amd64"}
    else:
        formats = {".deb": "deb", ".appimage": "appimage", ".rpm": "rpm"}
        aliases = {"arm64", "aarch64"} if architecture == "aarch64" else {"amd64", "x86_64", "x64"}
    suffix = path.suffix.lower()
    if suffix not in formats or path.parent != bundle / formats[suffix] or path.is_symlink() or not path.is_file():
        return False
    match = re.fullmatch(r"(.+?)[ _-]" + re.escape(version) + r"[ _-](.+)", path.stem, re.IGNORECASE)
    if match is None:
        return False
    normalized = lambda value: re.sub(r"[ _-]", "", value).casefold()
    if normalized(match[1]) not in {normalized(product), normalized(package)}:
        return False
    marker = match[2].casefold()
    if suffix in {".dmg", ".deb", ".appimage"}:
        return marker in aliases
    if suffix == ".exe":
        return any(marker == alias + "-setup" for alias in aliases)
    if suffix == ".msi":
        return any(re.fullmatch(re.escape(alias) + r"(?:_[a-z]{2,3}-[a-z0-9]{2,8})?", marker) for alias in aliases)
    return any(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*\." + re.escape(alias), marker) for alias in aliases)


def apple_command(arguments, *, operation, timeout=120):
    """Never print a failed command or captured output containing credentials."""
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(f"{operation} failed. Check the Apple configuration and retry.") from None
    if result.returncode:
        raise RuntimeError(f"{operation} failed. Check the Apple configuration and retry.")
    return result.stdout


def notarize_installer(path):
    api_key = {"--key": "APPLE_API_KEY_PATH", "--key-id": "APPLE_API_KEY", "--issuer": "APPLE_API_ISSUER"}
    apple_id = {"--apple-id": "APPLE_ID", "--password": "APPLE_PASSWORD", "--team-id": "APPLE_TEAM_ID"}
    for method in (api_key, apple_id):
        if all(os.environ.get(name) for name in method.values()):
            credentials = [argument for flag, name in method.items() for argument in (flag, os.environ[name])]
            break
    else:
        raise ValueError("DMG notarization needs App Store Connect API key credentials or Apple ID credentials.")
    output = apple_command(["xcrun", "notarytool", "submit", str(path), *credentials,
        "--wait", "--output-format", "json"],
        operation="DMG notarization submission", timeout=1800)
    try:
        result = json.loads(output)
    except (ValueError, TypeError):
        raise RuntimeError("DMG notarization did not return a valid result. Check the Apple submission status.") from None
    if not isinstance(result, dict) or result.get("status") != "Accepted":
        raise RuntimeError("DMG notarization was not accepted. Check the Apple submission status before distributing it.")
    apple_command(["xcrun", "stapler", "staple", str(path)], operation="DMG ticket stapling")
    identifier = result.get("id")
    return {"installer": path.name, "status": "Accepted",
            "submission_id": identifier if isinstance(identifier, str) and re.fullmatch(r"[a-fA-F0-9-]{36}", identifier) else None}


def verify_macos_app(bundle, configuration, backend):
    app = bundle / "macos" / (configuration["productName"] + ".app")
    if not app.is_dir() or app.is_symlink():
        raise ValueError("The expected macOS application bundle is missing.")
    with (app / "Contents/Info.plist").open("rb") as source:
        info = plistlib.load(source)
    if not isinstance(info, dict) or info.get("CFBundleIdentifier") != configuration["identifier"] or info.get("CFBundleShortVersionString") != backend["version"]:
        raise ValueError("The macOS application has a different product or version. Rebuild before collecting it.")
    embedded = json.loads((app / "Contents/Resources/backend/backend-build.json").read_text())
    if embedded != backend:
        raise ValueError("The macOS application contains a stale or different Python runtime. Rebuild before collecting it.")
    executable = (app / "Contents/MacOS" / info.get("CFBundleExecutable", "")).resolve()
    if not executable.is_file() or not executable.is_relative_to((app / "Contents/MacOS").resolve()):
        raise ValueError("The macOS application executable is unavailable.")
    expected = "arm64" if backend["target"].startswith("aarch64-") else "x86_64"
    architectures = apple_command(["lipo", "-archs", str(executable)], operation="macOS architecture verification").split()
    if set(architectures) != {expected}:
        raise ValueError("The macOS application has a different CPU architecture than its Python runtime.")
    apple_command(["codesign", "--verify", "--deep", "--strict", str(app)], operation="macOS code-signature verification")
    return app


def validate_output(output, target):
    if output.exists():
        if output.is_symlink() or not output.is_dir():
            raise ValueError("Choose an artifact output directory, not a file or symbolic link.")
        if any(output.iterdir()):
            try:
                previous = json.loads((output / "bundle-manifest.json").read_text())
            except (ValueError, OSError):
                raise ValueError("Refusing to replace a nonempty directory without an IAS bundle manifest.") from None
            if not isinstance(previous, dict) or previous.get("application") != "IAS Explorer" or previous.get("target") != target:
                raise ValueError("The output directory belongs to another product or target.")


def collect(target, output, notarized=False, notarize=False):
    if not re.fullmatch(r"(?:aarch64|x86_64)-(?:apple-darwin|pc-windows-msvc|unknown-linux-gnu)", target or ""):
        raise ValueError("Choose a native Rust target triple.")
    if (notarized or notarize) and not target.endswith("-apple-darwin"):
        raise ValueError("Notarization options apply only to macOS installers.")
    if notarized and notarize:
        raise ValueError("Choose either notarization submission or validation of existing notarization.")
    marker = ROOT / "desktop/runtime/backend/backend-build.json"
    backend = json.loads(marker.read_text())
    if backend["target"] != target:
        raise ValueError("The installer and staged Python runtime have different targets.")
    configuration = json.loads((ROOT / "desktop/tauri.conf.json").read_text())
    if configuration["version"] != backend["version"]:
        raise ValueError("The configured application and Python runtime have different versions.")
    package = tomllib.loads((ROOT / "desktop/Cargo.toml").read_text())["package"]["name"]
    parent = target_directory()
    locations = [parent / target / "release/bundle", parent / "release/bundle"]
    bundle = next((path for path in locations if path.is_dir()), None)
    if bundle is None:
        raise ValueError("No release bundles found. Run desktop:build first.")
    if output.is_symlink():
        raise ValueError("The artifact output directory cannot be a symbolic link.")
    output = output.expanduser().resolve()
    if output == bundle.resolve() or output.is_relative_to(bundle.resolve()):
        raise ValueError("Put collected artifacts outside the build's bundle directory.")
    validate_output(output, target)
    installers = sorted(path for path in bundle.glob("*/*") if installer_matches(path, bundle,
        target=target, product=configuration["productName"], package=package, version=backend["version"]))
    if not installers:
        raise ValueError("No matching product/version/architecture installers were produced for this platform.")
    if any(path.stat().st_mtime_ns < marker.stat().st_mtime_ns for path in installers):
        raise ValueError("An installer predates the staged Python runtime. Rebuild before collecting artifacts.")
    submissions = []
    if target.endswith("-apple-darwin"):
        app = verify_macos_app(bundle, configuration, backend)
        if notarize or notarized:
            apple_command(["codesign", "--verify", f"-R={DEVELOPER_ID_REQUIREMENT}", str(app)],
                          operation="Application Developer ID verification")
            apple_command(["xcrun", "stapler", "validate", str(app)], operation="Application notarization validation")
            for path in installers:
                apple_command(["codesign", "--verify", "--strict", f"-R={DEVELOPER_ID_REQUIREMENT}", str(path)],
                              operation="DMG Developer ID verification")
                if notarize:
                    submissions.append(notarize_installer(path))
                apple_command(["xcrun", "stapler", "validate", str(path)], operation="DMG notarization validation")
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=".ias-artifacts-", dir=output.parent))
    files = []
    try:
        for path in installers:
            destination = staged / path.name
            shutil.copy2(path, destination)
            files.append({"name": path.name, "bytes": destination.stat().st_size, "sha256": digest(destination)})
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        changed = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        report = {"application": "IAS Explorer", "version": backend["version"], "target": target,
                  "source_commit": commit, "working_tree_modified": bool(changed),
                  "notarized": bool(notarized or notarize), "notarization_submissions": submissions,
                  "backend": backend, "installers": files}
        (staged / "bundle-manifest.json").write_text(json.dumps(report, indent=2) + "\n")
        (staged / "SHA256SUMS").write_text("".join(f"{item['sha256']}  {item['name']}\n" for item in files))
        backup = output.with_name(output.name + ".previous-" + uuid4().hex) if output.exists() else None
        if backup:
            output.replace(backup)
        try:
            staged.replace(output)
        except OSError:
            if backup:
                backup.replace(output)
            raise
        if backup:
            shutil.rmtree(backup)
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    print(json.dumps({"target": target, "installers": files}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--output", type=Path, required=True)
    signing = parser.add_mutually_exclusive_group()
    signing.add_argument("--notarized", action="store_true", help="Require existing stapled notarization on the application and every DMG")
    signing.add_argument("--notarize", action="store_true", help="Submit macOS DMGs to Apple, staple accepted tickets, and validate the app and DMGs")
    args = parser.parse_args()
    try:
        collect(args.target, args.output, args.notarized, args.notarize)
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Could not collect desktop artifacts: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
