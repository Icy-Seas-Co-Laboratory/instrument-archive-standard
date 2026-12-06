# Tauri bundle acceptance — 2026-12-03

The Apple Silicon application and DMG were built and exercised on macOS 26.7.3. The app advertises macOS 13 as its minimum; the frozen runtime's 39 native images require at most macOS 12. An actual macOS 13 machine was not available. Other platforms are configured in CI and have not been built locally.

The final installer is 79,584,293 bytes (75.90 MiB), with an ad hoc signature and no notarization. Its identity is recorded in [SHA256SUMS](SHA256SUMS) and [bundle-manifest.json](bundle-manifest.json). The working tree includes this implementation and earlier uncommitted project work; this is not a published release.

## Observed native behavior

The release executable launched with `PATH=/nonexistent`, no Python environment variables, and an isolated generated workspace. Its WebKit window authenticated and displayed the real Explorer interface. Native folder selection accepted a path containing spaces, an en dash, and Greek delta and refreshed the source catalog.

A real 20,000-observation archive registered and displayed both selected channels over full coverage. Overview plots contained 500 and 619 points. Native CSV Save As cancellation retained the prepared export; retry saved 40,000 full-resolution values to a Unicode filename. Exact integer timestamps and endpoint rows were checked from the resulting file.

Publisher preflight and conversion ran through the frozen app: three acquisition records and one ancillary file were retained, source reconciliation and validation passed, and no GPS correction was applied. The two CTD event timestamps were exactly `1657602104664751050` and `1657602105664751050` nanoseconds, independently checked using Decimal arithmetic on the original LabVIEW timestamp strings.

Cmd+Q stopped the shell/backend and released the workspace lock. The final DMG mounted read-only, contained the Applications link and correctly signed nested app, and passed the complete backend smoke check from inside the mounted image. It was unmounted afterward. Details: [native-acceptance.json](native-acceptance.json).

## Automated verification

- Python suite: 506 passed before the later packaging-only artifact collector tests; the collector has 19 additional passing tests. The final 101-test desktop/recovery subset also passed after the packaging changes.
- Frontend: 55 unit tests and 24 real-service browser tests passed, including large queries, CSV export, publisher conversion, and exact timestamps.
- Rust: 5 tests passed, including generated Tauri permission resolution for allowed and denied origins/windows. Rust formatting and Clippy with warnings denied passed.
- Svelte checking and ESLint passed; `git diff --check` passed.
- Frozen runtime and bundled/DMG copies passed authentication, one-use session bootstrap, Parquet reads, a 20,001-point exact grid, bounded overview, paginated observations, complete 20,001-row CSV, and graceful shutdown without Python or Node on PATH. See [bundled-backend-smoke.json](bundled-backend-smoke.json) and [dmg-backend-smoke.json](dmg-backend-smoke.json).
- Build preparation verified recorded source/asset hashes, executable identity, target/version agreement, and native macOS minimum versions. A deliberately mismatched source hash was rejected before bundling.

## Distribution scope

The build workflow prepares native macOS ARM/Intel, Windows NSIS, and Linux Debian installers, then uploads checksums and manifests. Optional macOS release signing submits and staples the DMG in addition to validating the app's notarization. Real Developer ID signing/notarization, clean-machine installation, Windows/Linux native execution, and quitting during a long-running native import remain release acceptance tasks. No release, updater, or external publication was created.

See [desktop build instructions](../../../desktop-builds.md) for building, installation, and signing configuration.
