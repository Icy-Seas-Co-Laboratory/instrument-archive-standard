#!/usr/bin/env python3
"""Prepare this checkout once, then open the local TAS Explorer application.

Only the standard library is needed to run this bootstrap. Installed TAS wheels
already contain the interface and can use ``tas open`` directly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
MINIMUM_PYTHON = (3, 11)
MINIMUM_NODE = (22, 12)


class SetupError(Exception):
    """A setup failure with an operator-facing next step."""


def run(command, *, root=ROOT, capture=False):
    try:
        return subprocess.run(
            [str(part) for part in command], cwd=root, check=True,
            text=True, capture_output=capture,
        )
    except FileNotFoundError as error:
        raise SetupError("Could not start {}. Check that it is installed.".format(command[0])) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip() if capture else "See the messages above."
        raise SetupError("{} did not finish successfully. {}".format(Path(command[0]).name, detail)) from error


def version_of(python):
    try:
        result = run([python, "-c", "import json,sys; print(json.dumps(list(sys.version_info[:2])))"], capture=True)
        return tuple(json.loads(result.stdout))
    except (SetupError, ValueError, TypeError):
        return ()


def ensure_supported_python():
    if sys.version_info >= MINIMUM_PYTHON:
        return
    candidates = ["python3.14", "python3.13", "python3.12", "python3.11", "python3", "python",
                  "/opt/homebrew/bin/python3", "/usr/local/bin/python3"]
    for name in candidates:
        candidate = shutil.which(name)
        if candidate and version_of(candidate) >= MINIMUM_PYTHON:
            os.execv(candidate, [candidate, str(Path(__file__).resolve()), *sys.argv[1:]])
    raise SetupError("Python 3.11 or newer is needed. Install it from https://www.python.org/downloads/, then open TAS Explorer again.")


def environment_python(root):
    environment = root / ".venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not environment.exists():
        print("Setting up TAS Explorer's Python environment (first launch)…", flush=True)
        run([sys.executable, "-m", "venv", environment], root=root)
    if (not (environment / "pyvenv.cfg").is_file()
            or not python.is_file() or version_of(python) < MINIMUM_PYTHON):
        raise SetupError(
            "The existing .venv is not a usable Python 3.11+ environment. "
            "Move or rename it, then launch again. TAS has left it unchanged."
        )
    return python


def ensure_dependencies(root, python):
    probe = (
        "import sys; from pathlib import Path; "
        "import icyseas_telemetry, fastapi, uvicorn, pyarrow; "
        "assert Path(icyseas_telemetry.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())"
    )
    try:
        run([python, "-c", probe, root / "src"], root=root, capture=True)
    except SetupError:
        print("Installing TAS and Parquet support (first launch or missing dependencies)…", flush=True)
        run([python, "-m", "pip", "install", "-e", str(root) + "[parquet]"], root=root)


def source_files(root):
    frontend = root / "explorer"
    paths = [frontend / name for name in (
        "package.json", "package-lock.json", "svelte.config.js", "vite.config.ts", "scripts/build-local.mjs",
    )]
    for directory in (frontend / "src", frontend / "static"):
        if directory.is_dir():
            paths.extend(path for path in directory.rglob("*") if path.is_file())
    return {
        path.relative_to(frontend).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(paths) if path.is_file()
    }


def local_build_current(root):
    output = root / "src/icyseas_telemetry/explorer_static"
    try:
        manifest = json.loads((output / "build-manifest.json").read_text(encoding="utf-8"))
        if (manifest.get("schema_version") != 1 or manifest.get("application") != "tas-explorer"
                or not (output / "index.html").is_file()
                or manifest.get("source_files") != source_files(root)):
            return False
        assets = manifest.get("assets")
        if not isinstance(assets, dict) or "index.html" not in assets:
            return False
        for label, digest in assets.items():
            path = output / label
            if not path.resolve().is_relative_to(output.resolve()):
                return False
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                return False
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def build_interface(root):
    if local_build_current(root):
        return
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise SetupError(
            "This checkout needs its interface built once. Install Node.js 22.12+ (or a newer LTS) "
            "with npm from https://nodejs.org/, then launch again. A packaged TAS installation "
            "with the interface included does not need Node.js."
        )
    version = run([node, "--version"], root=root, capture=True).stdout.strip().lstrip("v")
    try:
        supported = tuple(int(part) for part in version.split(".")[:2]) >= MINIMUM_NODE
    except ValueError:
        supported = False
    if not supported:
        raise SetupError("Node.js {} is too old to build Explorer. Install Node.js 22.12+ or a newer LTS, then launch again.".format(version))
    print("Preparing the Explorer interface. This may take a minute…", flush=True)
    frontend = root / "explorer"
    lock_hash = hashlib.sha256((frontend / "package-lock.json").read_bytes()).hexdigest()
    installed = frontend / "node_modules/.tas-launcher-package-lock"
    if not installed.is_file() or installed.read_text(encoding="utf-8") != lock_hash:
        run([npm, "ci", "--include=dev"], root=frontend)
        installed.write_text(lock_hash, encoding="utf-8")
    run([npm, "run", "build:local"], root=frontend)
    if not local_build_current(root):
        raise SetupError("The interface build did not produce a complete matching app. Run npm --prefix explorer run build:local and check its output.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Set up and open TAS Explorer from this checkout.")
    parser.add_argument("--pause-on-error", action="store_true", help="Keep a double-click launch window open when setup fails")
    arguments, explorer_arguments = parser.parse_known_args(argv)
    try:
        ensure_supported_python()
        print("TAS Explorer", flush=True)
        python = environment_python(ROOT)
        ensure_dependencies(ROOT, python)
        build_interface(ROOT)
        print("Opening Explorer. Keep this window open while you work; press Ctrl+C here to stop.\n", flush=True)
        run([python, "-c", "from icyseas_telemetry.cli import main; raise SystemExit(main())", "open", *explorer_arguments])
        return 0
    except KeyboardInterrupt:
        print("\nTAS Explorer stopped.", flush=True)
        return 0
    except (SetupError, OSError) as error:
        print("\nTAS Explorer could not start.\n{}\n".format(error), file=sys.stderr, flush=True)
        if arguments.pause_on_error and sys.stdin.isatty():
            try:
                input("Press Return to close this window…")
            except (EOFError, KeyboardInterrupt):
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
