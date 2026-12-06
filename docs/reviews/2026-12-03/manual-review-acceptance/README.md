# Scientific archive review acceptance — 2026-12-03

The dedicated settings page now distinguishes applied settings, the local editing draft, and the saved revision. Numbered processing stages and persistent actions make the preparation workflow easier to review. Source metadata, explicit unit conversion, input eligibility, smoothing/low-pass controls, interpolation/aggregation limits, and output tests remain backend-owned policies.

The visualization page adds a separate **Flag period** mode beside **Drag to zoom**, plus **Manage period flags** for direct entry and existing reviews. Selecting a period seeds an exact editable interval from one source plot. Searchable target groups can include hidden channels without changing plotted selection. A review step presents boundaries, severity, reason, and target list before persistence. Suspect/fail bands use each series' backend snapshot; draft shading is distinct and disappears after saving. Editing, retraction with a reason, reactivation through revision, and chronological audit history preserve earlier decisions. Desktop and mobile forms and Help text were checked.

## Scientific and storage checks

- Half-open nanosecond intervals preserve typed nine-digit boundaries and explicit UTC offsets; system timestamps are not corrected to GPS.
- Source manual QC precedes eligibility/filtering. Rejected intervals stop smoothing/IIR contamination and interpolation across a fouled gap, including intervals with zero acquisitions. Nearest samples on the same clean side remain eligible. Explicitly permitted suspect/fail contributors retain their QC evidence.
- Requested-time manual QC follows output tests. Original QC, inherited source review evidence, direct interval flags, and output tests remain separately inspectable. Missing QC 9 is not weakened by a manual fail.
- Related operations capture one immutable review revision. Cached plots, page cursors, queued channel requests, and exports reject stale/concurrent revisions rather than mixing review states. A concurrent edit prevents publishing an export. Exact availability statistics remain independent of annotation changes.
- Native observations, sparse/dense grids, processed rows, full-resolution pages, and CSV/manifest evidence agree. The duplicate-timestamp fallback also overlays manual QC.
- Archive source files, original records, and historical source policies remain unchanged. Audited snapshots live under `analysis/manual-flags/`; portable copies retain them. Saves use the archive writer lock and compare-and-swap revision checks. Tests cover read-only archives, busy writers, corruption, and unsafe paths.
- Processing engine version `tas-analysis-2` records the IIR contributor-QC correction and invalidates old processing identities. Saved schema-1 definitions from engine 1 remain readable/listable with integrity checked against their recorded digest. Execution and new saves use the current engine; old revision bytes remain immutable. Unknown future identities are rejected.

## Validation

The complete Python suite passed **650 tests**; see [python-tests.txt](python-tests.txt). The focused manual-review set passed **54 tests**, including source preservation, hidden targets, exact boundaries, history/retraction, barriers, snapshot consistency, stale pages, and concurrent export rejection; see [manual-backend-tests.txt](manual-backend-tests.txt). Frontend checking and ESLint were clean, and **76 frontend unit tests** passed. All **28 real-backend browser workflows** passed against the freshly built static interface; see [browser-tests.txt](browser-tests.txt).

The final Apple Silicon app and the application in its read-only mounted DMG both passed frozen runtime smoke tests with no Python or Node on PATH. These exercise authenticated local operation, Parquet, a 20,001-target query, full-resolution pages/CSV, nearest/aggregation/low-pass policies, precise manual intervals, hidden targets, native/processed evidence, stale revision rejection, edit/retract/history, export manifests/checksums, restart persistence, exact metadata-cache reuse, and shutdown. Scientific fixture hashes remained unchanged. See [app-runtime.json](app-runtime.json) and [dmg-runtime.json](dmg-runtime.json). Strict/deep code-signature checks passed; the disk image was detached afterward.

The installer is `.desktop-build/artifacts/aarch64-apple-darwin/TAS Explorer_0.2.0_aarch64.dmg`. Its SHA-256 is `4a90ec3778d7c60fd95c54ce0951d854f76139c19926aef44ce39d982352139e`; [bundle-manifest.json](bundle-manifest.json) records the build identity. This is an ad hoc-signed local development bundle, not a notarized public release. Other native platforms were not built locally. The user's installed/running app and original cruise archives were not replaced or edited.

## Visual evidence

The following screenshots were visually inspected:

- [Desktop settings](settings-desktop.png) and [mobile settings](settings-mobile.png).
- [Exact interval and target review](manual-period-review.png) and [mobile review](manual-period-review-mobile.png).
- [Previously hidden channel with saved fail band](hidden-channel-flag-bands.png).

Operator instructions and API details are in [manual-quality-review.md](../../../manual-quality-review.md).
