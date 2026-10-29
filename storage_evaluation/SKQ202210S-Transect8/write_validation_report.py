"""Render the final report from completed, inspectable local evidence."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent


def read(name):
    return json.loads((ROOT / name).read_text())


def main():
    diagnosis = read('diagnosis.json')
    final = read('final_storage.json')
    equivalence = read('equivalence_checks.json')
    validation = read('archive_validation.json')
    preservation = read('preservation_checks.json')
    portability = read('portability_checks.json')
    interfaces = read('query_checks.json')
    tests = read('test_results.json')
    package = read('package_checks.json')
    assert all(item['passed'] for item in (equivalence, preservation, portability, interfaces, tests, package))
    assert validation['valid'] and not validation['errors'] and not validation['warnings']
    source, archive = final['source_bytes'], final['archive_bytes']
    baseline = diagnosis['baseline_bytes']
    original_segments = diagnosis['file_components_bytes']['segment_sqlite']
    compact = final['compact_inline_segments_bytes']
    referenced = final['compact_reference_segments_bytes']
    parquet = final['parquet_segments_bytes']
    lines = [
        '# Storage optimization validation report', '',
        '**PASSED.** The complete self-contained optimized archive is '
        f'**{archive:,} bytes ({final["expansion_ratio"]:.6f}× the source)**. '
        f'The original archive was {baseline:,} bytes ({baseline/source:.6f}×). '
        f'The reduction is {baseline-archive:,} bytes ({100*(1-archive/baseline):.3f}%).', '',
        f'The 2× ceiling is {2*source:,} bytes; the result is {2*source-archive:,} bytes below it. '
        'Sizes are recursive logical file sizes, not APFS allocated blocks, hard-link savings, or a compressed delivery bundle.', '',
        '## Complete archive and preservation', '',
        '| Component | Bytes |', '|---|---:|',
        f'| All 577 originals, once | {final["components"]["source"]:,} |',
        f'| 95 Parquet segments | {parquet:,} |',
        f'| Configuration, revisions, manifest, catalog, checksums | {final["components"]["other"]:,} |',
        f'| **Total: {final["files"]} files** | **{archive:,}** |', '',
        'The archive is [optimized_archive/](optimized_archive/). Original source bytes are uncompressed and unchanged, '
        'including CSV headers, blank lines, and `.DS_Store`. Every acquisition record uses a verified byte offset and length '
        'into an archive-local original. No raw acquisition bytes are retained a second time inside the Parquet event rows. '
        f'All {final["referenced_records"]:,} records were referenced after exact comparison, removing '
        f'{final["removed_duplicate_payload_bytes"]:,} duplicate payload bytes.', '',
        'The retained originals alone occupy 1× source size. The typed, queryable scientific representation and its metadata '
        f'add {archive-source:,} bytes ({100*(archive/source-1):.3f}% of source size). '
        'This is demonstrated overhead for the selected transparent-original retention mode, not an information-theoretic minimum.', '',
        '## Measured savings by stage', '',
        '| Segment representation | Bytes | Saved from preceding stage |', '|---|---:|---:|',
        f'| Original SQLite | {original_segments:,} | — |',
        f'| Compact event SQLite, inline payloads | {compact:,} | {original_segments-compact:,} |',
        f'| Compact event SQLite, verified source references and vacuum | {referenced:,} | {compact-referenced:,} |',
        f'| Parquet, Zstandard level 3 | {parquet:,} | {referenced-parquet:,} |', '',
        'These are exact sums of all 95 production segments, not representative projections. The first reduction combines '
        'removal of sample/QC child rows, repeated strings/times/provenance, and duplicated native/materialized cells; these '
        'interacting changes cannot be assigned independent additive byte savings. The source-reference stage also reclaims '
        'page/index space. The new manifest and newly retained filesystem metadata add 203,992 bytes outside those segment '
        'savings. Per-segment measurements are in [compaction_metrics.json](compaction_metrics.json).', '',
        f'Full migration, reference verification, Parquet cell round trips, and sealing took {final["conversion_seconds"]:.3f} seconds. '
        'This archival transformation performs more work than live ingestion. The controlled actual-writer benchmark, including '
        'its separate sealing timings, is reported in [STORAGE_BENCHMARKS.md](STORAGE_BENCHMARKS.md).', '',
        '## Exhaustive equivalence', '',
        f'- All **{equivalence["records_compared"]:,} records** and **{equivalence["samples_compared"]:,} channel samples** '
        'match across all 95 segment identities. Every row was compared, not a statistical sample.',
        '- Record/sample IDs, acquisition ordering, source/native/normalized timestamps, sequence values, parser diagnostics, '
        'native payload bytes, typed native/scientific values, float64 bits, calibration references, and processing versions match.',
        '- Baseline stored QC flags and individual reasons match results computed by the new sample-local retrieval adapter '
        'for this deployment. No temporal QC or correction was introduced.',
        '- Exact configuration and immutable revision bytes match. All 577 original-file hashes and sizes match the source inventory.',
        '- Generic first/latest, half-open windows, synchronized `at`, and regular-series results match the baseline. '
        'An off-grid exact-only request remains unavailable and is not silently interpolated.', '',
        'Length-delimited, canonical row digests preserve scalar types and floating-point bits while ignoring Python object aliasing '
        'and JSON key order. Regression tests distinguish adjacent floats and signed zero. Per-segment proofs include both file hashes '
        'and decoder-source identity. The final aggregate freshly rehashed every segment, configuration, and original source; '
        'it reused full-row proofs only when those identities matched. This digest encoding is evaluation machinery, not an archive format.', '',
        'Evidence: [equivalence_checks.json](equivalence_checks.json), [segment_evidence/](segment_evidence/), '
        '[diagnosis.json](diagnosis.json).', '',
        '## Structural, interface, and portability checks', '',
        f'- `Archive.validate()` passed all 95 segments and 577 originals, with no errors or warnings '
        f'({validation["elapsed_seconds"]:.3f} seconds). It checks source/reference bounds, metadata against immutable TOML, '
        'typed values, identity/order, footer coverage/counts, checksums, and catalog consistency.',
        '- SHA-256 snapshots confirm all **577 original source files and 770 baseline archive files** are unchanged.',
        '- All seven real FastAPI endpoints passed on the optimized archive, including exact native-record Base64 transport.',
        '- An independent APFS copy contained 772 byte-identical files, queried without a catalog, rebuilt all 95 catalog entries, '
        'and returned matching native bytes and latest/at/series observations. CLI inspect/channels/raw/latest/series passed on that copy. '
        'The copy was removed after verification; the optimized archive was not modified.',
        f'- Full test suite: **{tests["summary"]}**. The one warning is the existing upstream Starlette/httpx deprecation. '
        'Tests cover arrays/uint64, lazy calibration applicability and exactness, range/missing QC, true policy-defined gaps, '
        'duplicate/out-of-order/null times, mixed-format restarts, multiline source references, corruption, and failed publication.',
        '- The 0.2 wheel builds successfully. Every packaged Python module matches source, and an isolated installation queries '
        'the real Parquet archive through the installed package.', '',
        'Evidence: [archive_validation.json](archive_validation.json), [preservation_checks.json](preservation_checks.json), '
        '[query_checks.json](query_checks.json), [portability_checks.json](portability_checks.json), '
        '[test_results.txt](test_results.txt), [package_checks.json](package_checks.json).', '',
        '## Scientific and performance boundaries', '',
        'This validates storage/retrieval equivalence, not missing instrument calibration certificates or clock accuracy. '
        'The deployment remains explicitly uncalibrated/unknown-unit where the source registry lacks evidence. '
        'LabVIEW timestamp normalization is unchanged; no drift, latency, or image-timing correction was applied. '
        'Synthetic tests separately demonstrate actual calibrated and interpolated outputs.', '',
        'QC is calculated on each retrieved value from its immutable channel definition: missing/invalid values and configured '
        'fail/suspect range bounds only. New v0.2 configurations reject rate-of-change and flatline policies. Gap reporting uses '
        'explicit retrieval/interpolation limits and never invents a sampling cadence or inserts stored missing observations. '
        'Legacy stored temporal QC is readable for compatibility but is not applied to new compact data.', '',
        'The production profile is fixed **4,096-row groups, Zstandard level 3**. The controlled benchmark also tests '
        '60/300/1,800-second groups and levels 3/6; these are distinct policies. On the dominant roughly 16 Hz CTDs, 4,096 rows '
        'span about 256 seconds. Group size is an implementation setting, not a scientific assumption. Some Parquet and compact '
        'Python reads are slower than the original indexed schema; the benchmark reports these costs rather than claiming an '
        'across-the-board speedup. Fresh-process reads are not guaranteed OS-cold; measurements used one non-isolated Mac.', '',
        '## TAS v0.2 recommendation', '',
        '**Adopt the compact instrument-event model and sample-local retrieval QC as normative for v0.2.** '
        'This complete deployment satisfies the lossless 2× target with substantial room. Recommend Parquet/Zstandard as the '
        'sealed archival profile and compact SQLite for live recording; retain SQLite-only operation and the v0.1 read adapter. '
        'Keep retention modes explicit, preserve immutable TOML authority, and require verified transactional snapshot publication. '
        'Compression level and row-group tuning should remain profile settings. Additional instrument deployments and independent '
        'reader implementations are still needed before claiming broad interoperability beyond these fixtures.', '',
        'See [STORAGE_ANALYSIS.md](STORAGE_ANALYSIS.md), [STORAGE_BENCHMARKS.md](STORAGE_BENCHMARKS.md), '
        '[STORAGE_ARCHITECTURE.md](STORAGE_ARCHITECTURE.md), and [SPECIFICATION.md](../../SPECIFICATION.md).', '',
    ]
    (ROOT / 'VALIDATION_REPORT.md').write_text('\n'.join(lines))


if __name__ == '__main__':
    main()
