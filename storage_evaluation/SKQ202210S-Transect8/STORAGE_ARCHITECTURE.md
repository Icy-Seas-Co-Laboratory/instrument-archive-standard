# Proposed TAS v0.2 storage architecture

Use compact SQLite for live acquisition and standard Parquet with Zstandard for sealed archival segments, behind the existing generic reader. The complete deployment passed preservation reconciliation and scientific query comparison: 865,913,817 bytes, or 1.613460× source size. This supports adopting the architecture for TAS v0.2. Benchmark evidence and complete acceptance checks are in `STORAGE_BENCHMARKS.md` and `VALIDATION_REPORT.md`; this reference implementation does not establish independent-reader interoperability by itself.

## What changes

The baseline stores 4,812,716 instrument events as 25,750,239 channel rows plus 51,500,478 QC rows. Native and materialized values are identical for every DPI channel row. Repeated provenance, type strings, timestamps, per-test reasons, and indexes dominate the measured 12,563,949,836-byte archive. The diagnosis identifies zero freelist/WAL overhead, so vacuuming cannot remove the underlying repeated logical content.

The new live layout stores one typed row per original instrument event. Columns preserve original record identity, acquisition order, all event/reception/acquisition times, native timestamp text, source sequence, and channel values. Channel sample IDs remain stable for traceability. Small dictionaries move repeated record/source/sample metadata out of each event; unusual metadata can remain inline rather than growing a dictionary without bound. Live indexes cover event and reception time. No per-channel child rows are required to store unchanged source quantities.

The single `instruments.toml` remains the scientific authority. Exact immutable revision bytes identify the applicable parser, channel types/units, calibration, QC, and interpolation. `format.json` describes codec/layout/retention only. The lightweight SQLite catalog indexes actual coverage/counts and can be rebuilt from either segment format.

## Calibration and QC

Typed native values remain available. Modes distinguish unchanged values, a stored distinct scientific value, and a verified lazy calibration. Lazy mode applies only when the frozen identity/affine/polynomial transform reproduces the original typed result exactly with the same applicability/revision. Array and integer native precision is retained. An unrecognized/custom materialized result is kept rather than replaced with a guessed formula.

There is no QC store in compact rows. A thin retrieval adapter evaluates missing values and configured single-value gross range using the frozen definition; results expose primary flag and individual test reasons. `not_evaluated` remains explicit. True policy-defined gaps are reported separately in evaluated queries, without inserting observations. Temporal rate/flatline processing is excluded from new compact scope; stored legacy temporal QC remains readable in v0.1 segments. Recomputing flags from a frozen policy is different from silently changing that policy.

The DPI registry supplies no unverified calibration or scientific bounds. CTD units, signal calibration, physical hardware identity, and clock accuracy remain unresolved where source evidence does not establish them. LabVIEW epoch interpretation is explicit and performs no drift/latency correction.

## Standard sealed representation

Parquet stores the compact typed event columns with Zstandard compression and bounded row groups carrying event-time statistics. Production uses 4,096 rows and Zstandard level 3; the controlled benchmarks separately compare time-oriented groups. Scalars use native numeric/string types, timestamps remain integer nanoseconds, and binary payloads are BINARY. Small footer metadata describes schema/dictionaries and real coverage/counts. It contains data and whitelisted declarations, not executable instrument code. Readers recreate only the small metadata decoder in memory and load bounded row groups; they do not reconstruct a whole SQLite data file merely to query one instant.

Each export compares every physical cell with the compact SQLite staging representation before publishing the Parquet file. The new output uses `.pending` files/directories, SHA-256 sidecars, and a rebuilt catalog. Scratch representations are removed only inside the new output after verification; the input archive is untouched. A final directory rename publishes the archive. A failure leaves an explicitly unfinished output for inspection.

Compressed SQLite remains an evaluated alternative. Its decompression/reopening cost and storage result must be compared with Parquet rather than inferred from compression ratio alone. The implemented production reader supports legacy SQLite, compact SQLite, and sealed Parquet; it does not introduce a proprietary binary container or require a separate database server.

## Preservation modes

| Mode | Exact preservation promise | How native records are retrieved |
|---|---|---|
| Source-reference | Original files once, including skipped headers/blanks and ancillary files when `source_root` is supplied; manifest records all original paths/bytes/hashes | Verified byte offset and length into archive-local originals; unmapped payloads remain inline |
| Inline | Instrument record bytes and logical provenance; no whole-file guarantee for skipped headers/blank lines/ancillary files | Inline bytes after resolving old source references; storage-only retained paths cleared |

The production DPI export uses source-reference retention and supplies all 577 original files, including `.DS_Store`. Every mapped slice is compared against its baseline native bytes before replacing its duplicate payload. Source files are copied exactly once and SHA-256 verified. This removes double retention without sacrificing whole-source reconstruction. The physical-line ordinal option is justified by the verified DPI adapter; it is not a generic CSV shortcut.

Inline benchmarks have a different whole-file preservation capability. Their smaller size cannot be presented as an equivalent whole-source archive without this distinction. No candidate may reduce precision, quantize values, discard duplicate timestamps, downsample, replace binary data with hex/Base64 storage, or fabricate a scientific measurement to meet a size target.

## Interface and validation

Python, CLI, and `/v1` HTTP remain stateless logical interfaces. Observation rows expose native/scientific value, units, derived QC, calibration/configuration versions, and record identity regardless of physical format. Native payload retrieval returns exact bytes. Existing latest/window/at/series operations keep half-open boundaries, duplicate-time tie rules, eligibility policies, explicit unavailable reasons, and `data_gap` reporting. No caller needs to choose a format-specific endpoint.

Structural validation checks immutable definitions/identity bindings, SQLite/FK integrity, Parquet physical time/count metadata, typed finite values and binary widths, source byte bounds/manifests/checksums, invalid-record/sample separation, acquisition/segment identity uniqueness, sealed sidecars, and catalog consistency. Catalog absence/staleness is repairable; missing source or revision bytes are not.

An independent streaming equivalence audit compares every logical baseline/candidate record and channel sample, all IDs/times/native/materialized values, calibration revisions, retrieved QC flags/reasons, provenance, generic query outputs, and reconstructed hashes for all 577 sources. Original source/baseline file hashes are checked against the initial snapshot. This is the completion criterion for migration, beyond a structurally valid file or favorable benchmark sample.

## Reproduction

Install the optional sealed-format reader and use a new output path:

```sh
python -m pip install -e '.[parquet,test]'
tas compact reference_deployments/SKQ202210S-Transect8/archive \
  --output /path/to/new-optimized-archive \
  --format parquet --retention source-reference \
  --source-root /path/to/original/SKQ202210S-Transect8 \
  --physical-line-ordinals --row-group-size 4096 --compression-level 3
tas validate /path/to/new-optimized-archive
tas rebuild-index /path/to/new-optimized-archive
```

The original files and baseline archive must remain separate and unchanged. Preserve the diagnosis and benchmark reports beside the new archive. Rebuilding its catalog verifies discoverability; the separate equivalence audit establishes complete content reconciliation.
