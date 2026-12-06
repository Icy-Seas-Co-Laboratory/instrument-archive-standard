# Build and distribute IAS Explorer

IAS Explorer can be packaged as a Tauri desktop application containing the existing Python data service and its dependencies. Users of the finished application do not need Python, Node.js, Rust, a repository checkout, or a terminal. The Python package, CLI, and browser launcher remain available for scripting and development.

## Install and use a desktop build

On macOS, open the DMG and copy **IAS Explorer.app** to Applications. Open the application, choose your archive/source folders, and use the existing Explorer screens. The desktop application provides native folder selection and Save As for completed CSV exports. Its startup screen reports service startup or failure without opening a terminal.

The default data workspace is `~/Documents/IAS Explorer`. Archives, acquisition files, registrations, job status, and caches stay outside the application bundle. Replacing the application does not replace your data. Closing the application during an active import offers the choice to keep working or wait for the import to finish before quitting. Other pending read/export work stops during shutdown.

The locally exercised target is **Apple Silicon macOS 13 or newer**. Local builds use an ad hoc signature and are **not notarized**; they are development/test artifacts and may be blocked by Gatekeeper when downloaded or transferred. A normal public macOS distribution needs an Apple Developer ID signature and notarization. Intel macOS, Windows, and Linux native builds are configured in CI, but were not executed on those platforms during local implementation. Windows also depends on the system WebView2 runtime; validate installation on the intended Windows machines before distributing it.

## Native architecture

Tauri owns the application window, native dialogs, service lifecycle, and close behavior. It launches a bundled, frozen Python executable from its resources and connects the existing Explorer interface to that process on an ephemeral loopback port. A per-launch token authenticates service access; the browser interface uses an HttpOnly session cookie after controlled startup. The shell restricts navigation and does not expose arbitrary shell execution to the interface.

Python continues to own timestamp parsing, preservation, archive reads/writes, scientific policies, large-query summaries, and CSV preparation. Native Save As copies the prepared CSV directly to the chosen file through a bounded stream; the file does not pass through a JavaScript blob or large IPC message.

The frozen runtime uses PyInstaller's **one-folder** layout. `ias-backend` (`ias-backend.exe` on Windows) and its `_internal` directory must remain together under the app's `backend/` resources. Do not distribute or move the executable by itself.

## Build prerequisites

Build each installer on its own operating system and CPU architecture. The Python interpreter, Rust host target, and requested bundle target must match. The build wrapper refuses cross-platform or cross-architecture freezing rather than embedding an incompatible Python runtime.

- **Python 3.12** is the recommended packaging interpreter and is used by CI.
- **Node.js 24** with npm builds the browser interface and runs the Tauri CLI.
- **Rust 1.94.1**, rustfmt, and Clippy are pinned in `desktop/rust-toolchain.toml`.
- **PyInstaller 6.22.3** and the packaging dependency versions are constrained by [requirements/desktop-build.txt](../requirements/desktop-build.txt).
- Install the platform's native compiler/SDK and [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/): macOS command-line developer tools, Windows C++ build tools/SDK, or Linux webview development libraries.

From the repository root, create a separate packaging environment:

```sh
python3.12 -m venv .desktop-build/venv
.desktop-build/venv/bin/python -m pip install \
  -c requirements/desktop-build.txt -e '.[desktop]'
npm --prefix explorer ci
rustup toolchain install 1.94.1 --profile minimal --component rustfmt --component clippy
```

On Windows, use `py -3.12 -m venv .desktop-build/venv` and `.desktop-build/venv/Scripts/python.exe` for the Python commands. The build wrapper automatically prefers this packaging environment. Set `IAS_DESKTOP_PYTHON` to an explicit interpreter path when using another environment.

The Linux CI image installs the following build libraries:

```sh
sudo apt-get install -y libwebkit2gtk-4.1-dev build-essential libxdo-dev \
  libssl-dev libayatana-appindicator3-dev librsvg2-dev fonts-dejavu-core
```

## Build the application and installer

The complete native build is one command:

```sh
npm --prefix explorer run desktop:build -- --ci
```

It builds the static Explorer interface, freezes the Python/Arrow runtime, stages that runtime under `desktop/runtime/backend/`, then runs Tauri's native build and bundler. On macOS this produces an application bundle and DMG. To choose specific native formats or state the host target explicitly:

```sh
npm --prefix explorer run desktop:build -- --ci \
  --target aarch64-apple-darwin --bundles app,dmg
```

Use `x86_64-apple-darwin` on an Intel Mac, `x86_64-pc-windows-msvc --bundles nsis` on Windows x64, or `x86_64-unknown-linux-gnu --bundles deb` on Linux x64. These examples are native builds, not cross-compilation instructions.

To prepare the frontend and frozen service without compiling/bundling Tauri:

```sh
npm --prefix explorer run desktop:prepare
# Equivalent: npm --prefix explorer run desktop:build -- --prepare-only
```

After a verified preparation, `desktop:build -- --skip-prepare --ci` reuses the staged runtime. Rebuild preparation whenever Python or Explorer source changes. `npm --prefix explorer run desktop:dev` prepares the service and starts the native development shell.

Tauri output is normally under `desktop/target/release/bundle/` or `desktop/target/<target>/release/bundle/` when an explicit target is supplied. `CARGO_TARGET_DIR` can change that location. Look for `macos/IAS Explorer.app` and a `dmg/` installer on macOS, `nsis/` on Windows, or `deb/` on Linux. Generated runtime/build/output directories are ignored by Git.

## Verify and collect artifacts

The frozen-service smoke check removes system Python and Node from the child process's PATH, exercises real archive/query/export behavior, and checks shutdown:

```sh
python scripts/smoke_desktop_backend.py desktop/runtime/backend/ias-backend \
  --output .desktop-build/frozen-smoke
```

Use `desktop/runtime/backend/ias-backend.exe` on Windows. The smoke-check driver itself still runs with the developer's Python; the application process uses its bundled interpreter.

Collect an installer and checksums with:

```sh
python scripts/collect_desktop_artifacts.py \
  --target aarch64-apple-darwin \
  --output .desktop-build/artifacts/aarch64-apple-darwin
```

The collector writes installer files, `SHA256SUMS`, and `bundle-manifest.json`. It accepts only matching product/version/architecture installer names in the expected bundle-format directories, rejects installers older than the staged runtime, and verifies the macOS app's product, version, architecture, embedded runtime manifest, and nested code signatures. Temporary `rw.*` files, other products, and other versions are excluded. Managed artifact output is replaced as a complete set, so old installers are not left in the uploaded folder.

The manifest identifies the native target, backend dependencies and source hashes, source commit, and whether the working tree was modified. `CARGO_TARGET_DIR` may be absolute or relative to the repository root. A checksum establishes artifact identity, not the publisher's identity or macOS notarization.

For a macOS app already signed/notarized by Tauri, add `--notarize` to submit the finished DMG to Apple using `APPLE_ID`, `APPLE_PASSWORD`, and `APPLE_TEAM_ID`. The collector requires an **Accepted** result, staples the DMG ticket, and validates stapled notarization on both the application and DMG before copying/checksumming the final installer. Submission output and credential-bearing commands are not printed. `--notarized` is a separate validation-only option for artifacts already stapled; it validates both app and DMG and does not submit anything. The two options cannot be combined.

Before general distribution, test the installed application on a clean target machine, including native dialogs, large selections, exports, active-job shutdown, and access to external/removable source folders. Local unit/browser checks do not replace testing the actual platform webview and installer.

## CI and optional macOS release signing

[Desktop bundles](../.github/workflows/desktop-bundles.yml) can be started manually, or by a `desktop-v*` tag. Its native matrix is:

| Runner target | Output |
| --- | --- |
| Apple Silicon macOS | `.app` and `.dmg` |
| Intel macOS | `.app` and `.dmg` |
| Windows x64 | NSIS installer |
| Linux x64 | Debian package |

The workflow runs frontend/Rust checks, builds the native package, exercises the frozen service, runs focused Python desktop/artifact/recovery tests, and uploads installers/manifests/checksums as workflow artifacts for 14 days. Windows skips the symlink-creation cases that depend on runner privileges; macOS/Linux run them. It **does not publish a release**. Defining this workflow does not mean those remote builds have been run successfully.

Manual runs default to unsigned/ad hoc builds. To request macOS signing and notarization, select `signed_macos` and configure all of these repository secrets:

- `APPLE_CERTIFICATE`: base64-encoded Developer ID Application `.p12` certificate.
- `APPLE_CERTIFICATE_PASSWORD`: password protecting that certificate.
- `APPLE_SIGNING_IDENTITY`: matching Developer ID Application identity.
- `APPLE_ID`: the Apple account email used for notarization.
- `APPLE_PASSWORD`: its app-specific notarization password.
- `APPLE_TEAM_ID`: the Apple developer team identifier.

The [signing helper](../scripts/ci_macos_signing.py) imports the certificate into an ephemeral CI keychain and restores/removes it in the workflow's cleanup step. Tauri receives the signing/notarization configuration only for the selected macOS jobs and signs/notarizes the application. The collector then uses `--notarize` to submit, staple, and validate the finished DMG before artifact upload. Supplying no release identity produces an ad hoc local macOS signature; it does not create a notarized release. Tag-triggered builds do not enable the manual signing option automatically.

There is no automatic updater or release publication in this implementation. Future application updates should replace the app while preserving the separate data workspace and archive format.

Existing `~/Documents/TAS Explorer` workspaces are reused in place when no `~/Documents/IAS Explorer` workspace exists. This preserves remembered archive and source locations without moving user data. An explicit workspace selection takes precedence.
