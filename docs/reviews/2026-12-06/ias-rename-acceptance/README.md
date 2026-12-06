# IAS rename acceptance — 2026-12-06

The project is **Icy Seas Instrument Archive Standard (IAS)**, with **IAS Explorer** as the application. Both the GitHub repository and physical checkout directory are now `instrument-archive-standard`. Python uses distribution `icyseas-ias` and package `icyseas_ias`; launchers, native application identity, build scripts, exports, environment configuration, API routes and current documentation use IAS.

## Compatibility

Existing `tas` commands and `icyseas_telemetry` imports remain supported. Legacy Python submodules resolve to the same canonical module objects, preserving class identities and avoiding duplicate service state. Existing `/api/tas/` clients share the guarded `/api/ias/` API. Previously documented runtime environment variables remain fallbacks to the IAS equivalents. Browser preferences and analysis drafts read legacy keys and write IAS keys.

New workspaces use `~/Documents/IAS Explorer`; an existing `~/Documents/TAS Explorer` workspace is reused in place when no IAS workspace exists. Explicit workspace choices take precedence. User data is not moved or rewritten. The old local checkout path is a compatibility symlink to the renamed physical directory, preserving absolute references in existing catalogs and historical evidence. Editable Python environments were reinstalled against the new directory.

Archive identifiers, Parquet metadata keys, analysis engine identities, manual-review versions and scientific-equivalence digests retain their existing values. The full suite verifies both earlier archive layouts. Historical review reports and reference-deployment evidence retain their original names and recorded paths.

## Validation

- Full Python suite: **663 passed**, one optional local-deployment test skipped because its source dataset was unavailable.
- Compatibility tests: **31 passed**, with a final **11 passed** after strengthening canonical module identity assertions.
- Frontend: **89 passed**; Svelte checks reported no errors or warnings; ESLint passed.
- Full local browser suite: **31 passed**. The additional legacy-route test passed against both the Python local server and the SvelteKit proxy. The workspace workflow also passed against the Node development server.
- Native Rust shell: **5 passed**.
- A fresh isolated installation of the wheel verified both command names, Python import aliases, packaged UI assets and a valid synthetic archive.
- Apple Silicon app and read-only mounted DMG passed the frozen-runtime smoke suite: authenticated local API, Parquet reads, 20,001-target retrieval, bounded plots, complete pages/CSV, backend processing, saved profiles, manual quality review, exact timestamps, native source selection, restart persistence and unchanged scientific fixtures.
- The DMG app passed strict, deep signature verification; the disk was detached after testing. The IAS home screen was visually reviewed.

The app is ad hoc signed and not notarized. Other native platforms were not built locally. The installer was built from the validated working tree before the rename commit; the recorded source hashes identify its exact contents. Generated app bundles, source datasets and runtime state are excluded from Git. The installed TAS app was left unchanged.

Installer (repository-relative): `.desktop-build/artifacts/ias/aarch64-apple-darwin/IAS Explorer_0.2.0_aarch64.dmg`. The tested installer identity is recorded in `SHA256SUMS` and `bundle-manifest.json`.
