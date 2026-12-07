"""Import temporary macOS signing and notarization credentials for CI."""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys


def security(*arguments):
    result = subprocess.run(["security", *arguments], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("The macOS signing keychain operation failed. Check the configured certificate and signing secrets.")
    return result.stdout


def write_private_file(path, content):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(content)


def initialize():
    required = ("APPLE_CERTIFICATE", "APPLE_CERTIFICATE_PASSWORD", "APPLE_API_ISSUER",
                "APPLE_API_KEY", "APPLE_API_PRIVATE_KEY")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("Signed builds need the following CI secrets: " + ", ".join(missing))
    directory = Path(os.environ["RUNNER_TEMP"])
    state = directory / "ias-signing-state.json"
    if state.exists():
        raise ValueError("An earlier signing keychain has not been cleaned up.")
    certificate = directory / "ias-signing.p12"
    api_key = directory / "ias-notarization.p8"
    keychain = directory / "ias-signing.keychain-db"
    original = shlex.split(security("list-keychains", "-d", "user"))
    value = {"original": original, "keychain": str(keychain), "certificate": str(certificate),
             "api_key": str(api_key)}
    write_private_file(state, json.dumps(value).encode())
    password = secrets.token_urlsafe(32)
    # GitHub masks this generated value if a subprocess ever includes it in output.
    print("::add-mask::" + password)
    write_private_file(certificate, base64.b64decode(os.environ["APPLE_CERTIFICATE"], validate=True))
    write_private_file(api_key, base64.b64decode(os.environ["APPLE_API_PRIVATE_KEY"], validate=True))
    security("create-keychain", "-p", password, str(keychain))
    security("set-keychain-settings", "-lut", "21600", str(keychain))
    security("unlock-keychain", "-p", password, str(keychain))
    security("import", str(certificate), "-k", str(keychain), "-P",
             os.environ["APPLE_CERTIFICATE_PASSWORD"], "-T", "/usr/bin/codesign", "-T", "/usr/bin/security")
    security("set-key-partition-list", "-S", "apple-tool:,apple:,codesign:", "-s", "-k", password, str(keychain))
    security("list-keychains", "-d", "user", "-s", str(keychain), *original)
    identities = re.findall(r'"(Developer ID Application:[^"\r\n]+)"',
                            security("find-identity", "-v", "-p", "codesigning", str(keychain)))
    if len(identities) != 1:
        raise ValueError("The certificate must contain one usable Developer ID Application identity.")
    certificate.unlink(missing_ok=True)
    values = {"APPLE_SIGNING_IDENTITY": identities[0], "APPLE_API_KEY_PATH": str(api_key),
              "APPLE_API_ISSUER": os.environ["APPLE_API_ISSUER"], "APPLE_API_KEY": os.environ["APPLE_API_KEY"]}
    if any("\n" in value or "\r" in value for value in values.values()):
        raise ValueError("Invalid Apple signing configuration.")
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
        for name, value in values.items():
            output.write(f"{name}={value}\n")
    print("Release signing identity and notarization key imported.")


def cleanup():
    state = Path(os.environ["RUNNER_TEMP"]) / "ias-signing-state.json"
    if not state.exists():
        return
    value = json.loads(state.read_text())
    Path(value["certificate"]).unlink(missing_ok=True)
    Path(value["api_key"]).unlink(missing_ok=True)
    try:
        security("list-keychains", "-d", "user", "-s", *value["original"])
    finally:
        keychain = Path(value["keychain"])
        if keychain.exists():
            security("delete-keychain", str(keychain))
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
        print("Release signing operation failed. Confirm the Apple credentials and runner configuration.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
