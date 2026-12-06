# Publisher ingestion milestone acceptance

Completed 2026-12-03. Both supplied publisher collections pass source-preservation acceptance in compact SQLite and sealed Parquet. This verifies the original preflight snapshots, including exact native timestamp text, integer epoch conversion, source payloads, typed values, provenance, and retained rejected records. It does not establish computer-clock accuracy or approve scientific interpretation. No GPS correction was applied.

## Full collection results

| Check | SKQJ22 | SKQS22 |
| --- | ---: | ---: |
| Source files | 653 | 1,292 |
| Telemetry files | 580 | 861 |
| Retained ancillary files | 73 | 431 |
| Source bytes | 527,073,477 | 540,730,389 |
| Preserved acquisition records | 4,789,223 | 4,852,142 |
| Channel observations | 25,289,315 | 26,347,434 |
| Retained rejected records | 0 | 249 |
| Streams / channels | 9 / 58 | 12 / 75 |
| SQLite structural validation and full source reconciliation | Passed | Passed |
| Parquet structural validation and full source reconciliation | Passed | Passed |
| Relocation, catalog rebuild, and queries of every channel | Passed | Passed |
| Compact SQLite archive bytes | 2,070,137,486 | 2,128,234,666 |
| Sealed Parquet archive bytes | 869,372,488 | 871,954,528 |

The totals are **9,641,365 acquisition records and 51,636,749 channel observations**, with all 504 ancillary files retained. Observations include explicitly provisional positional fields; their presence does not establish scientific usability. Record and observation totals have different grains.

SKQS22 contains 249 checksum-disagreement records. Their original bytes, timestamps, and rejection diagnostics are preserved. The reviewed variant profiles account for 37,198 ten-field inclinometer records, 11,703 records under a misleading Fluorometer 2 heading, and 16,253 decimal Flowmeter records. Undocumented field meanings, units, and calibration remain unknown. The 13,734 frozen GPS-reference rows are retained and diagnosed rather than used for clock correction.

Every source row was compared with the archive using acquisition-bound values, exact native times, normalized times, QC, configuration/profile identity, and source provenance. Whole-file originals were verified separately. Reconciliation uses logical readers for the storage representations rather than relying on compact SQLite's physical tables. Small regression fixtures also cover legacy SQLite compatibility and deliberate corruption.

### Source snapshot boundary

All originally inventoried source-file hashes remained unchanged. During the long SKQJ22 Parquet comparison, Finder added a 6,148-byte `.DS_Store` to the original publisher directory. The comparison correctly failed its source-membership check even though its record and observation comparisons passed.

Acceptance did not delete that file or change the original measurements. An isolated copy of the original 653 inventoried files was made from the Desktop originals, with each original and copied hash checked against preflight. The complete Parquet comparison then passed against that frozen snapshot. The extra Finder metadata is recorded as an addition, not silently incorporated into the accepted snapshot. The guide recommends stable input copies for long builds and comparisons.

## Recovery and performance

A controlled SIGINT stopped the SKQJ22 build with 3,175,491 committed records in its interrupted journal. Resume verified the durable prefix and completed with all 4,789,223 records reconciled. The seven segments sealed before interruption retained exactly the same hashes through the final run. Regression tests additionally exercise abrupt process death, segment rotation before journal publication, initialization recovery, competing writers, and incompatible input changes.

| Measured phase, seconds | SKQJ22 | SKQS22 |
| --- | ---: | ---: |
| SQLite build including verification | 1,392.838 (resumed portion only) | 1,749.565 (uninterrupted) |
| Parquet export including validation | 502.975 | 517.866 |
| Full Parquet source reconciliation | 686.634 (frozen snapshot) | 755.755 |
| Relocation, catalog rebuild, validation, and queries | 100.937 | 106.307 |

The SKQS22 acceptance process reached 363,053,056 bytes peak RSS. A comparable peak for the entire SKQJ22 run was not captured. These local phase measurements are not end-to-end throughput guarantees; the SKQJ22 build timing excludes work before interruption.

A separate 10,000-record / 60,000-observation comparison of ordinary `writer.ingest` used identical compact configuration and source text. Create/ingest/seal took 8.658 seconds at the baseline commit and 1.472 seconds with bounded 1,000-record batches, an illustrative 5.88× local ratio. Logical payload/time/value/QC/provenance digests and final archive sizes matched. There was one run per variant, with cache, run order, and concurrent cruise work affecting timings. The fixture's exact 1 ms timestamp spacing is synthetic, not an inferred instrument rate.

## Automated and interface verification

- Python: 443 tests passed; one existing test-client deprecation warning.
- Frontend: 33 tests passed; Svelte/TypeScript reported zero errors and warnings; ESLint and production build passed.
- Browser: all 21 tests passed against both development and the production Node build.
- Publisher panels: ready and blocked flows inspected at 1280 px and 390 px, without document overflow.

The Explorer publisher panel uses the same preflight, bounded importer, and reconciliation service as the CLI. It registers an archive only after preservation checks pass and distinguishes structural integrity, source completeness, parser acceptance, and unevaluated scientific readiness. Interrupted publisher builds currently resume through the CLI; an in-page resume control and a one-command GUI launcher remain deferred.

## Evidence and local outputs

- [SKQJ22 results](SKQJ22-acceptance.json) and [SKQS22 results](SKQS22-acceptance.json): complete validation and reconciliation results, archive sizes, measurements, and source snapshot scope.
- [Source inventory](source-files.json): relative paths, sizes, SHA-256 hashes, dispositions, and selected profiles for all 1,945 original files.
- [Recovery evidence](recovery-acceptance.json): interruption, final record count, and sealed-segment hashes.
- [Batching comparison](ingestion-benchmark.json): baseline, settings, timing scope, and logical equivalence digests.
- [Final preflight binding verification](preflight-verification.json) and [tested implementation file hashes](implementation-files.json).
- [Explorer verification and screenshots](../../../../explorer/docs/VERIFICATION.md) and [publisher workflow guide](../../../publisher-ingestion.md).

Full datasets and generated archives remain outside version control under `.tas-explorer/publisher-acceptance-2026-12-03/`. Each cruise has an assessment at `CRUISE/archive`, a `CRUISE-parquet` snapshot, and a `CRUISE-relocated` copy used for portability checks. The SKQJ22 frozen source snapshot is under `frozen-input/SKQJ22/publishers` in that same ignored directory.

The implementation preserves the system-clock timeline for later AVI matching. GPS offset models, final correction, AVI integration, and a shared Pelagia deployment container remain subsequent work.
