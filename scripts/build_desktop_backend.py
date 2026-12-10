#!/usr/bin/env python3
"""Freeze the IAS service and its Python/Arrow runtime for the native host.

The complete output directory is a Tauri resource. Its executable and _internal
folder must remain siblings; users never need a system Python installation.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PYINSTALLER_VERSION = "6.22.3"


def host_target():
    machine = platform.machine().lower()
    architecture = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64", "x86_64": "x86_64"}.get(machine)
    if architecture is None:
        raise ValueError(f"Unsupported desktop build architecture: {machine}")
    if sys.platform == "darwin":
        return architecture + "-apple-darwin"
    if sys.platform == "win32":
        return architecture + "-pc-windows-msvc"
    if sys.platform.startswith("linux"):
        return architecture + "-unknown-linux-gnu"
    raise ValueError("Desktop bundles are supported on macOS, Windows, and Linux.")


def _digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def build(*, output: Path, target: str | None = None, codesign_identity: str | None = None):
    native = host_target()
    if target is not None and target != native:
        raise ValueError(f"The Python runtime must be built on its target host ({native}); requested {target}.")
    if sys.version_info < (3, 11):
        raise ValueError("Python 3.11 or newer is required for desktop builds.")
    try:
        actual = metadata.version("pyinstaller")
    except metadata.PackageNotFoundError:
        raise ValueError(f"Install desktop build dependencies first: python -m pip install '.[desktop]' (PyInstaller {PYINSTALLER_VERSION}).")
    if actual != PYINSTALLER_VERSION:
        raise ValueError(f"Desktop builds require PyInstaller {PYINSTALLER_VERSION}; found {actual}.")
    for dependency in ("gsw", "numpy", "pyarrow", "pydantic", "fastapi", "uvicorn"):
        try:
            metadata.version(dependency)
        except metadata.PackageNotFoundError:
            raise ValueError("Install Python/Parquet dependencies first: python -m pip install '.[desktop,parquet]'.")
    assets = ROOT / "src/icyseas_ias/explorer_static"
    if not (assets / "index.html").is_file() or not (assets / "build-manifest.json").is_file():
        raise ValueError("Build Explorer first: npm --prefix explorer run build:local")
    frontend = json.loads((assets / "build-manifest.json").read_text())
    for name, digest in frontend["assets"].items():
        candidate = (assets / name).resolve()
        if not candidate.is_relative_to(assets.resolve()) or _digest(candidate) != digest:
            raise ValueError("Explorer's packaged browser assets do not match their manifest. Rebuild build:local.")
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    work = ROOT / "build/desktop-backend" / native
    work.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
               "--name", "ias-backend", "--distpath", str(work / "dist"),
               "--workpath", str(work / "work"), "--specpath", str(work),
               "--paths", str(ROOT / "src"), "--collect-data", "icyseas_ias",
               "--collect-data", "pyarrow", "--collect-binaries", "pyarrow",
               "--add-data", f"{ROOT / 'src/icyseas_ias/transformations.py'}:icyseas_ias",
               "--hidden-import", "gsw._gsw_ufuncs", "--collect-submodules", "uvicorn", "--hidden-import", "pyarrow.parquet",
               "--hidden-import", "pyarrow._parquet", "--hidden-import", "pyarrow._compute",
               "--hidden-import", "pydantic_core._pydantic_core"]
    for module in ("pytest", "IPython", "matplotlib", "pandas", "scipy", "tkinter", "PyQt5", "PySide6", "torch", "numpy.tests", "pyarrow.tests"):
        command += ["--exclude-module", module]
    # PyInstaller already signs ad-hoc when no identity is supplied. Passing
    # the literal '-' instead enables hardened runtime without a Developer ID
    # team, causing its embedded libpython to fail library validation.
    if codesign_identity and codesign_identity != "-":
        command += ["--codesign-identity", codesign_identity]
    command.append(str(ROOT / "scripts/desktop_backend_entry.py"))
    subprocess.run(command, cwd=ROOT, check=True)
    frozen = work / "dist/ias-backend"
    executable = frozen / ("ias-backend.exe" if sys.platform == "win32" else "ias-backend")
    if not executable.is_file() or not (frozen / "_internal").is_dir():
        raise ValueError("PyInstaller did not produce the expected executable and _internal directory.")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    source_paths = [*sorted((ROOT / "src/icyseas_ias").glob("*.py")), ROOT / "scripts/desktop_backend_entry.py",
                    ROOT / "scripts/build_desktop_backend.py", ROOT / "pyproject.toml"]
    manifest = {"protocol_version": 1, "application": "ias-explorer-backend", "version": project["project"]["version"],
                "target": native, "python": platform.python_version(), "pyinstaller": actual,
                "frontend_source_fingerprint": frontend["source_fingerprint"],
                "frontend_manifest_sha256": _digest(assets / "build-manifest.json"),
                "dependencies": {name: metadata.version(name) for name in ("gsw", "numpy", "pyarrow", "pydantic", "pydantic_core", "fastapi", "uvicorn", "anyio")},
                "source_files": {str(path.relative_to(ROOT)): _digest(path) for path in source_paths},
                "executable_sha256": _digest(executable)}
    (frozen / "backend-build.json").write_text(json.dumps(manifest, indent=2) + "\n")
    staged = Path(tempfile.mkdtemp(prefix=".backend-staged-", dir=output.parent))
    try:
        shutil.copytree(frozen, staged, dirs_exist_ok=True, symlinks=True)
        if output.exists():
            # This is an explicit generated build directory, not a workspace.
            # Do not replace an arbitrary folder supplied by a mistyped option.
            if any(output.iterdir()) and not (output / "backend-build.json").is_file():
                raise ValueError(f"Refusing to replace a directory without a backend-build.json marker: {output}")
            shutil.rmtree(output)
        staged.replace(output)
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    print(f"Frozen desktop service for {native}: {output}", flush=True)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "desktop/runtime/backend")
    parser.add_argument("--target", help="Must match the native build host; cross-compiling Python dependencies is unsupported")
    parser.add_argument("--codesign-identity", default=os.environ.get("APPLE_SIGNING_IDENTITY"))
    args = parser.parse_args(argv)
    try:
        build(output=args.output, target=args.target, codesign_identity=args.codesign_identity)
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"Desktop backend build failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
