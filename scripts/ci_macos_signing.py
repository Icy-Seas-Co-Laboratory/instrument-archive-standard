"""Import a release certificate into an ephemeral CI keychain; never log secrets."""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys


def security(*arguments):
    result = subprocess.run(["security", *arguments], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("The macOS signing keychain operation failed. Check the configured certificate and signing secrets.")
    return result.stdout


def initialize():
    required = ("APPLE_CERTIFICATE", "APPLE_CERTIFICATE_PASSWORD", "APPLE_SIGNING_IDENTITY",
                "APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("Signed builds need the following CI secrets: " + ", ".join(missing))
    directory = Path(os.environ["RUNNER_TEMP"])
    state = directory / "ias-signing-state.json"
    if state.exists():
        raise ValueError("An earlier signing keychain has not been cleaned up.")
    certificate = directory / "ias-signing.p12"
    keychain = directory / "ias-signing.keychain-db"
    original = shlex.split(security("list-keychains", "-d", "user"))
    value = {"original": original, "keychain": str(keychain), "certificate": str(certificate)}
    descriptor = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump(value, output)
    password = secrets.token_urlsafe(32)
    # GitHub masks this generated value if a subprocess ever includes it in output.
    print("::add-mask::" + password)
    decoded = base64.b64decode(os.environ["APPLE_CERTIFICATE"], validate=True)
    descriptor = os.open(certificate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(decoded)
    security("create-keychain", "-p", password, str(keychain))
    security("set-keychain-settings", "-lut", "21600", str(keychain))
    security("unlock-keychain", "-p", password, str(keychain))
    security("import", str(certificate), "-k", str(keychain), "-P",
             os.environ["APPLE_CERTIFICATE_PASSWORD"], "-T", "/usr/bin/codesign", "-T", "/usr/bin/security")
    security("set-key-partition-list", "-S", "apple-tool:,apple:,codesign:", "-s", "-k", password, str(keychain))
    security("list-keychains", "-d", "user", "-s", str(keychain), *original)
    if os.environ["APPLE_SIGNING_IDENTITY"] not in security("find-identity", "-v", "-p", "codesigning", str(keychain)):
        raise ValueError("The imported certificate does not match APPLE_SIGNING_IDENTITY.")
    certificate.unlink(missing_ok=True)
    print("Release signing identity imported into an ephemeral keychain.")


def cleanup():
    state = Path(os.environ["RUNNER_TEMP"]) / "ias-signing-state.json"
    if not state.exists():
        return
    value = json.loads(state.read_text())
    try:
        security("list-keychains", "-d", "user", "-s", *value["original"])
    finally:
        keychain = Path(value["keychain"])
        if keychain.exists():
            security("delete-keychain", str(keychain))
        Path(value["certificate"]).unlink(missing_ok=True)
        state.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["import", "cleanup"])
    arguments = parser.parse_args()
    try:
        if sys.platform != "darwin":
            raise ValueError("macOS signing requires a macOS runner.")
        initialize() if arguments.operation == "import" else cleanup()
        return 0
    except (ValueError, OSError, RuntimeError, KeyError):
        print("Release signing setup failed. Confirm all required Apple secrets and the certificate identity are configured.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
