# Storage optimization validation report

**PASSED.** The complete self-contained optimized archive is **865,913,817 bytes (1.613460× the source)**. The original archive was 12,563,949,836 bytes (23.410445×). The reduction is 11,698,036,019 bytes (93.108%).

The 2× ceiling is 1,073,362,766 bytes; the result is 207,448,949 bytes below it. Sizes are recursive logical file sizes, not APFS allocated blocks, hard-link savings, or a compressed delivery bundle.

## Complete archive and preservation

| Component | Bytes |
|---|---:|
| All 577 originals, once | 536,681,383 |
| 95 Parquet segments | 328,832,501 |
| Configuration, revisions, manifest, catalog, checksums | 399,933 |
| **Total: 772 files** | **865,913,817** |

The archive is [optimized_archive/](optimized_archive/). Original source bytes are uncompressed and unchanged, including CSV headers, blank lines, and `.DS_Store`. Every acquisition record uses a verified byte offset and length into an archive-local original. No raw acquisition bytes are retained a second time inside the Parquet event rows. All 4,812,716 records were referenced after exact comparison, removing 536,662,864 duplicate payload bytes.

The retained originals alone occupy 1× source size. The typed, queryable scientific representation and its metadata add 329,232,434 bytes (61.346% of source size). This is demonstrated overhead for the selected transparent-original retention mode, not an information-theoretic minimum.

## Measured savings by stage

| Segment representation | Bytes | Saved from preceding stage |
|---|---:|---:|
| Original SQLite | 12,027,072,512 | — |
| Compact event SQLite, inline payloads | 1,553,424,384 | 10,473,648,128 |
| Compact event SQLite, verified source references and vacuum | 982,163,456 | 571,260,928 |
| Parquet, Zstandard level 3 | 328,832,501 | 653,330,955 |

These are exact sums of all 95 production segments, not representative projections. The first reduction combines removal of sample/QC child rows, repeated strings/times/provenance, and duplicated native/materialized cells; these interacting changes cannot be assigned independent additive byte savings. The source-reference stage also reclaims page/index space. The new manifest and newly retained filesystem metadata add 203,992 bytes outside those segment savings. Per-segment measurements are in [compaction_metrics.json](compaction_metrics.json).

Full migration, reference verification, Parquet cell round trips, and sealing took 1103.259 seconds. This archival transformation performs more work than live ingestion. The controlled actual-writer benchmark, including its separate sealing timings, is reported in [STORAGE_BENCHMARKS.md](STORAGE_BENCHMARKS.md).

## Exhaustive equivalence

- All **4,812,716 records** and **25,750,239 channel samples** match across all 95 segment identities. Every row was compared, not a statistical sample.
- Record/sample IDs, acquisition ordering, source/native/normalized timestamps, sequence values, parser diagnostics, native payload bytes, typed native/scientific values, float64 bits, calibration references, and processing versions match.
- Baseline stored QC flags and individual reasons match results computed by the new sample-local retrieval adapter for this deployment. No temporal QC or correction was introduced.
- Exact configuration and immutable revision bytes match. All 577 original-file hashes and sizes match the source inventory.
- Generic first/latest, half-open windows, synchronized `at`, and regular-series results match the baseline. An off-grid exact-only request remains unavailable and is not silently interpolated.

Length-delimited, canonical row digests preserve scalar types and floating-point bits while ignoring Python object aliasing and JSON key order. Regression tests distinguish adjacent floats and signed zero. Per-segment proofs include both file hashes and decoder-source identity. The final aggregate freshly rehashed every segment, configuration, and original source; it reused full-row proofs only when those identities matched. This digest encoding is evaluation machinery, not an archive format.

Evidence: [equivalence_checks.json](equivalence_checks.json), [segment_evidence/](segment_evidence/), [diagnosis.json](diagnosis.json).

## Structural, interface, and portability checks

- `Archive.validate()` passed all 95 segments and 577 originals, with no errors or warnings (138.940 seconds). It checks source/reference bounds, metadata against immutable TOML, typed values, identity/order, footer coverage/counts, checksums, and catalog consistency.
- SHA-256 snapshots confirm all **577 original source files and 770 baseline archive files** are unchanged.
- All seven real FastAPI endpoints passed on the optimized archive, including exact native-record Base64 transport.
- An independent APFS copy contained 772 byte-identical files, queried without a catalog, rebuilt all 95 catalog entries, and returned matching native bytes and latest/at/series observations. CLI inspect/channels/raw/latest/series passed on that copy. The copy was removed after verification; the optimized archive was not modified.
- Full test suite: **235 passed, 1 warning in 17.62s**. The one warning is the existing upstream Starlette/httpx deprecation. Tests cover arrays/uint64, lazy calibration applicability and exactness, range/missing QC, true policy-defined gaps, duplicate/out-of-order/null times, mixed-format restarts, multiline source references, corruption, and failed publication.
- The 0.2 wheel builds successfully. Every packaged Python module matches source, and an isolated installation queries the real Parquet archive through the installed package.

Evidence: [archive_validation.json](archive_validation.json), [preservation_checks.json](preservation_checks.json), [query_checks.json](query_checks.json), [portability_checks.json](portability_checks.json), [test_results.txt](test_results.txt), [package_checks.json](package_checks.json).

## Scientific and performance boundaries

This validates storage/retrieval equivalence, not missing instrument calibration certificates or clock accuracy. The deployment remains explicitly uncalibrated/unknown-unit where the source registry lacks evidence. LabVIEW timestamp normalization is unchanged; no drift, latency, or image-timing correction was applied. Synthetic tests separately demonstrate actual calibrated and interpolated outputs.

QC is calculated on each retrieved value from its immutable channel definition: missing/invalid values and configured fail/suspect range bounds only. New v0.2 configurations reject rate-of-change and flatline policies. Gap reporting uses explicit retrieval/interpolation limits and never invents a sampling cadence or inserts stored missing observations. Legacy stored temporal QC is readable for compatibility but is not applied to new compact data.

The production profile is fixed **4,096-row groups, Zstandard level 3**. The controlled benchmark also tests 60/300/1,800-second groups and levels 3/6; these are distinct policies. On the dominant roughly 16 Hz CTDs, 4,096 rows span about 256 seconds. Group size is an implementation setting, not a scientific assumption. Some Parquet and compact Python reads are slower than the original indexed schema; the benchmark reports these costs rather than claiming an across-the-board speedup. Fresh-process reads are not guaranteed OS-cold; measurements used one non-isolated Mac.

## TAS v0.2 recommendation

**Adopt the compact instrument-event model and sample-local retrieval QC as normative for v0.2.** This complete deployment satisfies the lossless 2× target with substantial room. Recommend Parquet/Zstandard as the sealed archival profile and compact SQLite for live recording; retain SQLite-only operation and the v0.1 read adapter. Keep retention modes explicit, preserve immutable TOML authority, and require verified transactional snapshot publication. Compression level and row-group tuning should remain profile settings. Additional instrument deployments and independent reader implementations are still needed before claiming broad interoperability beyond these fixtures.

See [STORAGE_ANALYSIS.md](STORAGE_ANALYSIS.md), [STORAGE_BENCHMARKS.md](STORAGE_BENCHMARKS.md), [STORAGE_ARCHITECTURE.md](STORAGE_ARCHITECTURE.md), and [SPECIFICATION.md](../../SPECIFICATION.md).
