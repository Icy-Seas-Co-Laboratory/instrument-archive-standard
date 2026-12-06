# Archives location acceptance — 2026-12-05

The Archives main screen exposes one global folder control: **Archives location**. The source-log folder is selected within the Ingestion build workflow; its most recent choice is remembered for convenience. Cancelling archive-folder selection preserves the current catalog. Help and launcher documentation follow the same navigation.

Validation: 88 frontend tests, 31 browser workflows, Svelte checks with no errors or warnings, and ESLint passed. The updated desktop screen was visually reviewed. The Apple Silicon app and read-only mounted DMG both passed the frozen-backend runtime smoke suite, including source-folder selection, source-root persistence, exact timestamps, retrieval processing, manual review and full-resolution export. The DMG app passed strict, deep signature verification and the disk was detached after testing.

The bundle is ad hoc signed and not notarized. Only Apple Silicon macOS was built locally. Tests used synthetic fixtures; installed applications, source logs and user archives were not changed.

Installer: `.desktop-build/artifacts/aarch64-apple-darwin/TAS Explorer_0.2.0_aarch64.dmg` (repository-relative). See `SHA256SUMS` and `bundle-manifest.json` for the tested artifact identity.
