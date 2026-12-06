# Large-selection Explorer acceptance

Completed 2026-12-03. Explorer accepts selections above 10,000 native observations and regular-grid evaluations. Plot output stays bounded, while observation pages and CSV retain full requested resolution. The requested grid interval and exact nanosecond timestamps are preserved; no GPS correction or scientific policy changes were introduced.

## Delivered behavior

- Background plot preparation reports progress, supports cancellation, and preserves previous plots until replacements arrive.
- Adaptive display budgets follow chart width and share a 12,000-row retention target across selected channels. Plot reduction selects original values rather than averaging them.
- The one-pass reducer distributes detail across the entire selection using equal-width adaptive rank buckets. First/last values, extrema, and quality/gap representatives remain available within the budget, with omitted quality observations reported.
- Disposable multiresolution summaries support repeated views and contained zooms. Partial edges are reread from original observations; relevant archive/configuration changes invalidate cached results.
- The observation browser pages actual observations or exact grid evaluations, with QC filtering, stable identities for duplicate times, cancellation, and a First page recovery action.
- Background CSV preparation reports progress and supports cancellation. The download contains all requested values, independently of plot reduction and display filters.
- `Archive.iter_series()` streams exact grids with bounded source pages, reusing neighbors and revision policies. The existing materialized `series()` and low-level page safety limits remain unchanged.

## Real cruise checks

The final scale runs queried **`ctd.01.temperature`**, one channel in each previously verified compact publisher archive. They do not claim to plot or export every channel in the cruise. Both runs used fresh summary directories.

| Check | SKQJ22 | SKQS22 |
| --- | ---: | ---: |
| Native observations represented | 1,559,927 | 1,662,633 |
| Points in initial overview, budget 1,800 | 755 | 800 |
| Initial metadata, seconds | 4.436 | 4.638 |
| First overview and summary build, seconds | 159.363 | 169.312 |
| Cached full overview, seconds | 0.156 | 0.164 |
| Observations in populated cached zoom | 516,098 | 556,477 |
| Cached zoom, seconds | 0.129 | 0.136 |
| Exact 20,001-point grid overview, seconds | 0.480 | 0.477 |
| Full-resolution grid export, rows | 20,001 | 20,001 |
| Grid preparation/export/download check, seconds | 0.469 | 0.506 |
| Distinct native records checked across consecutive pages | 3,000 | 3,000 |
| Peak test-process RSS, bytes | 137,789,440 | 138,985,472 |
| Measurement/configuration fingerprint unchanged | Yes | Yes |

These are illustrative local measurements on macOS 26.7.3 arm64 with Python 3.14.7. Both collection checks and other verification ran concurrently. Timings include test-client requests and polling; peak RSS includes downloaded CSV, parsed rows, and test-client objects, not just the plot worker. Browser memory and simultaneous plotting of every cruise channel were not measured. First-time full-cruise scans still take minutes; warm views avoid repeating the full scan.

For each collection, counts matched independently aggregated channel coverage. Sampled displayed values, QC, and source identities matched exact archive observation reads. The populated zoom was chosen from actual source points to avoid timing an empty multi-day gap. Every exported grid timestamp matched its expected integer-nanosecond position, including the final point. Archive measurement/configuration fingerprints were unchanged before and after the complete run.

## Verification

| Check | Result |
| --- | --- |
| Full Python suite | 498 passed; one existing test-client deprecation warning |
| Frontend suite | 46 passed |
| Svelte / TypeScript | 0 errors, 0 warnings |
| ESLint | Passed |
| Static local and Node production builds | Passed |
| Full browser suite against single Python app | 24 passed |
| Full browser suite against production Node app | 24 passed |
| Sealed Parquet selection / pages / complete CSV | 12,005 observations, passed |
| Actual wheel running with Node absent | 20,001 grid points, bounded plot, 2,000 paged evaluations, complete CSV, passed |

Regression tests cover duplicate timestamps, out-of-order records, missing/failed values, all supported interpolation methods, immutable revision boundaries, compact/legacy/Parquet reads, cache invalidation, cached edge/QC joins, stale responses, expired cursors, cancellation, partial export removal, and archive mutation during export. The 20,000-record distribution regression requires every quarter of both cold and cached overviews to receive at least 10% of displayed points, in addition to preserving endpoints and global extrema.

The browser tests use real 20,000-observation data and 20,000-point requested grids. They inspect a full-resolution page value absent from the overview, export every requested row, and cancel expensive queries/exports while retaining usable plots. Unit tests also bound retained display rows across 75 selected channels without refetching completed queries.

## Evidence and use

- [SKQJ22 measurements](SKQJ22.json) and [SKQS22 measurements](SKQS22.json).
- [Packaged application check and wheel SHA-256](wheel-runtime.json).
- [Tested implementation hashes](implementation-files.json).
- [Inspected large-data view](../../../../explorer/docs/screenshots/large-data-overview.png).
- [Operator guide](../../../explorer-large-datasets.md).
- [Repeatable scale-check script](../../../../scripts/verify_explorer_scale.py).

The generated wheel, temporary workspaces, caches, and detailed logs are ignored under `.tas-explorer/large-query-acceptance-2026-12-03/`. Full-resolution cruise acquisition sources were not imported or altered during these read-only checks. Restart Explorer through its normal launcher to load the updated backend and browser interface.
