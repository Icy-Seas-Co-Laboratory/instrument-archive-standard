# Archive opening and dedicated settings acceptance — 2026-12-03

Archive opening previously awaited exact per-channel statistics. On the user's SKQ archive this scanned 20 SQLite segments containing 4,789,227 acquisition records. Moving the editor alone would not remove this cost; the metadata request also needed a lightweight path.

## Observed backend timings

| Operation | Seconds | Segment aggregate scans |
| --- | ---: | ---: |
| Cold application-cache exact statistics | 12.018 | 20 |
| Catalog-only overview, 83 channels/11 streams | 0.0272 | 0 |
| Exact statistics reused by a fresh Python process | 0.0293 | 0 |

Archive configuration opening, safe file-tree inspection, and archive-info construction took 5.5 ms, 14.7 ms, and 14.6 ms respectively. Profiling attributed nearly all of the original statistics delay to SQLite aggregation. These are local backend measurements, not complete browser-render timings or cold physical-disk guarantees. Benchmarks read the user's archive without changing it and used an isolated disposable cache. See [overview-benchmark.json](overview-benchmark.json), [exact-benchmark.json](exact-benchmark.json), [fresh-process-benchmark.json](fresh-process-benchmark.json), and [metadata-profile.txt](metadata-profile.txt).

## Resulting behavior

- Explorer opens with `/metadata?detail=overview`. Published stream bounds are clearly estimated; unknown exact channel counts remain null rather than becoming zero or inferred counts.
- Exact coverage is opt-in and persists across backend restarts in a bounded, fingerprint-validated cache. Source/configuration/catalog/WAL changes invalidate it. Corrupt or unavailable cache files cannot replace authoritative statistics. An overview does not wait behind an in-flight exact scan.
- Full/Common range actions fetch exact channel bounds when necessary, then wait for an explicit query. Range inputs, Run, and Export remain disabled while that range update is in flight. Independent detailed-statistics loading does not block ordinary queries.
- Editing is on `/archives/{id}/settings`, linked from catalog cards, the compact profile picker, and channel details. This page loads metadata and profiles without mounting plots or issuing scientific queries.
- The explorer contains the compact profile picker and data controls. Switching profiles clears prior results and requires Run. Settings handoff, restored ranges, reloads, and absent catalog bounds cannot accidentally start a broad or unbounded query. Applied definitions are immutable snapshots; local editing drafts are separate from applied settings and saved archive revisions.
- Direct settings links and browser reloads work through the packaged Python SPA server, including a trailing slash. The user's already installed app and running workspace were not replaced during verification.

## Verification

The full Python suite passed **592 tests**, including 18 new opening tests. After adding the dedicated-route HTML allowlist, 44 relevant launcher/desktop/opening tests passed. Frontend checking, ESLint, and **69 unit tests** passed. All **27 browser workflows** passed, including settings reloads/drafts, profile revisions and explicit handoff, null/estimated coverage, missing catalog bounds, a deliberately delayed exact-range response, original-policy recovery, processed CSV/manifests, and desktop/mobile layouts.

The rebuilt Apple Silicon app and the application inside the read-only mounted DMG passed the frozen-runtime acceptance checks without Python or Node on PATH. These include the dedicated settings route, overview metadata, exact metadata surviving a real service restart, Parquet, large grids, pagination, profiles, processing, complete CSV/manifests, and shutdown. See [app-runtime.json](app-runtime.json) and [dmg-runtime.json](dmg-runtime.json). Nested code signatures passed strict/deep verification, and the test disk image was unmounted afterward.

Installer identity is recorded in [SHA256SUMS](SHA256SUMS) and [bundle-manifest.json](bundle-manifest.json). This is a local ad hoc-signed macOS development bundle, not a notarized public release. No release was published, and other native operating systems were not exercised locally.

The [explorer screenshot](explorer-desktop.png), [dedicated settings screenshot](settings-desktop.png), and [mobile settings screenshot](settings-mobile.png) were visually inspected. See the [retrieval guide](../../../retrieval-pipeline.md) for the user workflow.
