# IAS Explorer verification

## Large selections 2026-12-03

Selections above 10,000 now use bounded streaming evaluation, adaptive overviews, reusable summaries, full-resolution pages, and background exports. Progress/cancellation preserve completed plots. The existing scientific processing and exact timestamp contracts remain unchanged.

| Check | Result |
| --- | --- |
| Full Python suite | 498 passed; existing test-client deprecation warning |
| Frontend tests | 46 passed |
| Svelte / TypeScript, ESLint | Passed; 0 type errors/warnings |
| Static local and Node production builds | Passed |
| Full browser suites, single Python / production Node | 24 passed each |
| Cruise channel selections | 1,559,927 and 1,662,633 observations, passed |
| Cached populated zooms | 516,098 and 556,477 observations, about 0.13 seconds locally |
| Sealed Parquet pages and full export | 12,005 observations, passed |
| Wheel runtime without Node | 20,001-point grid / complete export, passed |

See the [acceptance report](../../docs/reviews/2026-12-03/large-query-acceptance/RESULTS.md) for measurement scope, first-scan timings, evidence, and limits. The [large-data guide](../../docs/explorer-large-datasets.md) explains the workflow. Inspected [overview and full-resolution browser](screenshots/large-data-overview.png).

## Local launcher and first use 2026-12-03

The single Python app, repository double-click entrypoints, persistent folder selection, sample-data action, and operator Help page are implemented. The installed browser interface runs without Node; the separate Node development/production workflow remains supported.

| Check | Result |
| --- | --- |
| Full Python suite | 466 passed; existing test-client deprecation warning |
| Frontend suite | 37 passed |
| Svelte / TypeScript, ESLint | Passed; 0 type errors/warnings |
| Static and Node production builds | Passed |
| Full browser suite against single Python app | 22 passed |
| Full browser suite against Node production app | 22 passed |
| Real repository/macOS startup, duplicate launch, shutdown | Passed |
| Actual wheel asset hashes and runtime with Node absent | Passed |

See the [launcher acceptance report](../../docs/reviews/2026-12-03/explorer-launcher/RESULTS.md) for measured scope and platform limits, and the [operator guide](../../docs/explorer-launcher.md) for launch and data-folder instructions. Inspected screenshots: [first-use screen](screenshots/launcher-home.png), [mobile help](screenshots/launcher-help-mobile.png).

## Publisher ingestion milestone 2026-12-03

The publisher panel now exercises complete preflight, explicit system-clock interpretation, compact builds, retained ancillary logs, and source reconciliation. Unknown layouts block construction; unresolved positional fields remain labeled as scientifically unidentified. No GPS correction is applied.

| Check | Result |
| --- | --- |
| Full Python suite | 443 passed; existing test-client deprecation warning |
| Svelte / TypeScript | 0 errors, 0 warnings |
| ESLint | Passed |
| Frontend unit/component tests | 33 passed |
| Production build | Passed |
| Full browser suite against development | 21 passed |
| Full browser suite against production Node build | 21 passed |
| Publisher panels at 1280px and 390px | Ready and blocked flows passed without document overflow |

The new browser tests use actual source files, parsers, storage, and APIs. They verify exact nanoseconds in the inspector, provisional positional text, whole-file camera-log retention, persisted completion, and separate reconciliation results. Backend tests cover interruption and abrupt process death, rotation commits before journal publication, input binding changes, all-empty CSV acquisitions, initialization recovery, concurrent build/reconciliation ownership, and source/record/value corruption.

Inspected screenshots: [publisher preflight](screenshots/publisher-preflight.png), [mobile publisher preflight](screenshots/publisher-preflight-mobile.png). The [publisher guide](../../docs/publisher-ingestion.md) documents the workflow and CLI recovery. The earlier sections below record historical verification at their stated dates.

## Initial Explorer verification 2026-10-21

Verified locally on 2026-10-21 with Python 3.14.7 and Node 24.5.0.

| Check | Result |
| --- | --- |
| Full Python pytest suite | 330 passed; one existing Starlette/httpx deprecation warning |
| Strict Svelte / TypeScript checking | 0 errors, 0 warnings |
| ESLint | Passed |
| Vitest unit/component suite | 23 passed |
| Playwright against the production Node build | 13 passed |
| Playwright against the development server | 13 passed |
| Production SvelteKit build (`adapter-node`) | Passed |
| npm dependency audit | 0 vulnerabilities |

The browser tests start a real isolated Python API, register and query actual synthetic IAS archives, and exercise archive validation, channel selection, multichannel unit panels, missing observations, QC filtering, original and calibrated values, raw record inspection, frozen policy provenance, native/at/grid/latest modes, zoom, pan, full-resolution CSV, a 5,000-observation downsampled channel, persisted imports, exact nanoseconds, empty archives, and a 390px mobile layout. Configuration tests create a missing TOML from actual CSV/JSONL samples, validate parser behavior and conservative defaults, preserve large integers and nanoseconds, review numeric epochs and missing tokens, reject source-schema changes and decimal precision loss, and prevent overwrites/traversal. Browser tests exercise automatic source inspection and validation, actual TOML creation, global/folder recursive selection with partial states, filtering, unsupported-source guards, automatic import mappings, explicit numeric timestamp units, and a 20-file single-stream import. Both configuration review and preview also fit a 390px viewport without document overflow. Only disconnected-backend and persisted failed-job UI scenarios use transport fixtures; backend import failures and interrupted jobs are independently tested using Python integration tests.

Ten browser screenshots were rendered and inspected:

- [Archive catalog](screenshots/archive-catalog.png)
- [Signal explorer and source inspector](screenshots/signal-explorer.png)
- [Interpolated estimate and supporting observations](screenshots/interpolated-inspector.png)
- [Completed historical import](screenshots/ingestion-completed.png)
- [Mobile explorer and observation inspector](screenshots/mobile-explorer.png)
- [Source-guided configuration creation](screenshots/configuration-wizard.png)
- [Mobile configuration review](screenshots/configuration-wizard-mobile.png)
- [Recursive folder selection and automatic grouping](screenshots/folder-source-selection.png)
- [Mobile folder selection](screenshots/folder-source-selection-mobile.png)
- [Live 576-file deployment draft](screenshots/live-source-draft.png)

Read-only verification against the running workspace confirmed **576 CSV files across nine folders → nine streams**, with all 576 files mapped and explicit clock choices required. No live configuration was saved and no live import was started. A separate production proxy check forwarded the complete 576-file mapping request (100,209 bytes) to backend validation, using a deliberately nonexistent configuration so no job or archive could be created. The API was restarted only while no jobs were active; the running client and configured roots were preserved.

The [README](../README.md) contains reproducible commands and operational limits. No public deployment or authentication was added; the application is intended for configured local archive/import roots and a single API worker.

## Responsiveness diagnosis — 2026-10-22

The live API and Vite client were running on ports 8008 and 5573. The 576-file import had completed successfully: 4,812,716 records, 25,750,239 samples and 58 channels. API CPU reached 231% while concurrent archive reads were pending; even the jobs endpoint subsequently exceeded a five-second timeout. Native sampling showed multiple AnyIO worker threads iterating SQLite records.

Source inspection identified full integrity validation on every catalog/detail read under the manager lock, full per-channel observation/QC decoding for metadata, and automatic full-deployment queries on archive open. The API now uses persisted catalog inspection fingerprints, explicit revalidation outside the shared lock, exact storage metadata aggregates and a bounded singleflight metadata cache. Long deployments initially query one minute; saved ranges require explicit execution. Hidden individual source mappings are mounted only when expanded.

After clearing pending read requests and restarting the API with no active imports, live sequential HTTP measurements on the imported archive were:

| Request | First | Repeat |
| --- | --- | --- |
| Archive catalog | 48 ms | 13 ms |
| Complete channel metadata | 4.47 s | 20 ms |
| Initial two-channel, one-minute query | 82 ms | — |
| Completed jobs | 32 ms | — |

The restarted API returned to 0.1% sampled CPU at idle. These are local request timings, not production capacity or Core Web Vitals claims. Full integrity checks, full-deployment scientific queries and full-resolution exports still perform the requested work; a small plot point limit alone does not bound computation. Changed archives and older registrations without a recorded file fingerprint display validation as not current until explicitly revalidated.

Fresh headless Chromium measurements against the running workspace also separated frontend rendering from API work. The ingestion page made only its ordinary jobs/candidates reads. Filtering 576 sources took 49 ms, expanding all files took 116 ms, and collapsing them took 62 ms in the initial sample. Selecting all files previously mounted 20 hidden mapping editors, each containing the complete source list; this created 11,752 `<option>` elements and a 105 ms browser long task.

| Selecting all 576 source files | Before lazy mapping controls | After |
| --- | --- | --- |
| Click through next rendered frames | 165 ms | 75 ms |
| Total DOM elements | 11,978 | 169 |
| Source mapping rows mounted while collapsed | 20 | 0 |
| `<option>` elements | 11,752 | 12 |
| Browser long tasks during selection | 105 ms | None observed |

Opening the individual mapping editors explicitly still mounts their controls; that measured a 102 ms long task. Bulk folder selection and stream assignment do not mount them. A regression test verifies that opening, applying another stream, collapsing and reopening retain the selected paths and stream assignments.

After the API restart, a fresh browser context opened the actual imported archive and rendered its two initial plots in **454 ms**, with metadata taking 21 ms and the bounded one-minute query 85 ms. First contentful paint was 164 ms; no browser long tasks were observed for that archive load. The [live archive screenshot](screenshots/live-archive-performance.png) was inspected. Only the automatic bounded query was issued: no full-coverage query, live import, configuration save or archive mutation was performed. Chromium `PerformanceObserver`, request timings and DOM counts supplied these measurements; a DevTools MCP trace was unavailable. These are single local samples, not field Core Web Vitals or capacity measurements.

Final responsiveness regression checks on 2026-10-22:

| Check | Result |
| --- | --- |
| Full Python pytest suite | 345 passed; existing Starlette/httpx deprecation warning |
| Strict Svelte / TypeScript checking | 0 errors, 0 warnings |
| ESLint | Passed |
| Vitest unit/component suite | 26 passed |
| Playwright against the development server | 15 passed, 28.6 s |
| Playwright against the rebuilt production Node server | 15 passed, 26.5 s |
| Production SvelteKit build | Passed |

The additional browser regressions verify lazy mapping controls with preserved assignments and a maximum 60-second automatic initial query when metadata reports broad deployment coverage. The latter modifies only the transport fixture's coverage metadata; the query itself runs against the real synthetic Python archive.

## Live selections and progressive channel queries — 2026-10-22

Channel selections now update the applied query automatically. Each channel uses its own request, at most two requests run concurrently, and completed plots and observations render while other channels remain pending. Adding a channel preserves completed results and unrelated in-flight requests; removing one removes its plot immediately. Range or mode changes still require Run query. Individual errors retain successful plots and expose a retry for only the affected channel.

The browser regressions hold real Python responses in transit to verify partial rendering, request preservation and the concurrency bound. Another fixture allows an old request to finish despite cancellation, then verifies that its result cannot overwrite the new range. A controlled channel-level HTTP 503 verifies isolated retry. Blank Latest queries are checked to send the same captured UTC evaluation instant for both selected channels. The [progressive loading screenshot](screenshots/progressive-channel-loading.png) shows a completed temperature plot and observation table while pressure remains pending.

| Check | Result |
| --- | --- |
| Full Python pytest suite | 355 passed; existing Starlette/httpx deprecation warning |
| Strict Svelte / TypeScript checking | Passed |
| ESLint | Passed |
| Vitest unit/component suite | 33 passed |
| Complete browser suite against development | 18 passed, 30.9 s |
| Complete browser suite against production Node build | 18 passed, 28.9 s |
| Additional production proxy cancellation regression | Passed, 105 ms test actions |
| Final production build including query cancellation transport | Passed |

The additional nineteenth regression posts a fresh cancellation UUID through the actual production SvelteKit proxy, then submits a small query with that UUID. The real Python API returns HTTP 499 before starting scientific query work, confirming cancel-before-arrival handling. This was run as a targeted test after the complete eighteen-test browser runs.

Read-only checks of the running imported archive also confirmed the workflow: the initial plots appeared in 340 ms, selecting the CTD temperature channel added its graph in 225 ms, and exactly three channel-query POSTs were issued in total (two initial AD channels plus the newly selected CTD channel). Deselecting the channel removed its plot immediately, and the browser reported no errors. These are individual local measurements; no full-coverage query, live import or configuration save was performed.
