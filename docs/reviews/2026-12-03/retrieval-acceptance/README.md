# Retrieval processing acceptance — 2026-12-03

Implemented a Python retrieval pipeline shared by direct library calls, Explorer plots, observation pages, and CSV exports. The frontend submits profile definitions and displays results. All scientific unit conversions, source eligibility, smoothing/low-pass filtering, interpolation, aggregation, and output quality tests execute in the backend.

## Performance

The user's original SKQ query requests 356 hourly targets on each of three channels. A direct backend evaluation completed in 0.64 seconds. The complete plot-query adapter, including profile metadata, simplification, and serialization, completed in:

| Policy | Evaluated values | Seconds |
| --- | ---: | ---: |
| Original recorded policies | 1,068 | 0.768 |
| Nearest sample within 30 seconds | 1,068 | 0.746 |
| Previous sample no older than 30 seconds | 1,068 | 0.790 |

These are cold backend measurements on the existing SKQ archive, with a new disposable plot cache, not end-to-end window latency. The original policies specify no interpolation, so all original-grid results remain unavailable. Explicit nearest/previous policies find values only within their stated limits; long gaps remain unavailable. No source data or scientific configuration was changed for these benchmarks. See [skq-query-benchmark.json](skq-query-benchmark.json).

Sparse grids use indexed neighbor seeks with operation-local connections and metadata shared across selected channels. Dense queries retain streaming. Segment-page pruning and selected-column reads avoid decoding later segments and unrelated channel/payload columns unnecessarily.

## Scientific behavior and reuse

Versioned profiles preserve original archive configuration and source records. Analysis revisions are immutable, digest-verified, protected against concurrent edits, and copied into portable compact snapshots. Source and output flags remain separate. Explicit time windows, interpolation tolerances, minimum contributor counts, warm-up/reset decisions, and quality history are part of the backend policy.

Tests cover pipeline ordering, irregular low-pass updates, filter context outside the visible range, gap/revision boundaries, source-versus-output quality, half-open aggregation windows, exact nanosecond grids, pathological duplicate groups, untimed acquisitions, reader ownership, cancellation, cache identity, and plot/page/CSV agreement. Native pages and exports retain duplicate acquisitions and unknown event times instead of inventing timestamps or dropping records.

## Verification

- Full Python suite: **574 passed**.
- Frontend: **65 unit tests**, Svelte checking, and ESLint passed.
- Browser: **25 real-service workflow tests passed**, including profile save/revise/apply, nearest/previous/low-pass/aggregation, output flags, source inspection, CSV and processing-manifest digests/checksums, original-policy recovery, and mobile layout. The changed Help/export-progress paths and retrieval workflow were rechecked against the final static build.
- Rust: **5 tests**, formatting, and Clippy with warnings denied passed.
- Frozen runtime, packaged app, and read-only mounted DMG passed offline tests without Python or Node on PATH. These include Parquet reads, a 20,001-point grid, observation pagination, full CSV, analysis-profile persistence, low-pass/nearest/aggregation processing, plot/page/export equivalence, manifest SHA-256, and graceful shutdown. See [frozen-runtime.json](frozen-runtime.json), [app-runtime.json](app-runtime.json), and [dmg-runtime.json](dmg-runtime.json).
- The nested macOS app signature passed strict/deep verification. The test DMG was unmounted afterward. The already installed user app and running workspace were left in place.

The installer is identified by [SHA256SUMS](SHA256SUMS) and [bundle-manifest.json](bundle-manifest.json). It is an Apple Silicon macOS development build with an ad hoc signature, not a notarized public release. Windows/Linux/Intel native execution was not available locally. No release was published.

## Current limits

Exponential low-pass filtering reads the full preceding contiguous history on an uncached request; persistent IIR checkpoints are a future optimization. Source-read progress and cancellation remain available. Mean/median and aggregation windows exceeding 100,000 source observations fail with an actionable error instead of clipping data. Aggregation is sample-weighted rather than time-weighted, and is an explicit alternative to interpolation.

See the [retrieval pipeline guide](../../../retrieval-pipeline.md). The [mobile settings screenshot](retrieval-settings-mobile.png) shows the ordered controls; scientific processing remains server-side.
