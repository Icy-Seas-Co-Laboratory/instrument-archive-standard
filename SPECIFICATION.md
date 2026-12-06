# Icy Seas Instrument Archive Standard: v0.2 reference implementation

This document describes implemented v0.2 behavior and v0.1 read compatibility. It is a candidate specification for review; storage measurements and complete preservation validation determine whether the changes should become normative. IAS does not certify compliance with external CF or QARTOD standards.

The project is now IAS. Existing archive format and processing identifiers retain their TAS values for byte and hash compatibility; the rename requires no archive migration.

## 1. Archive, configuration, and identity

An archive is a self-contained directory:

```text
deployment/
  instruments.toml
  format.json
  revisions/<sha256>.toml
  catalog.sqlite
  streams/<stream-key>/000001.sqlite
  streams/<stream-key>/000001.sqlite.sha256
  streams/<stream-key>/000002.parquet
  streams/<stream-key>/000002.parquet.sha256
  sources/<sha256>-<original-name>
  sources_manifest.json
```

`instruments.toml` is the single authority for instruments, native fields, units, parser behavior, calibration, sample-local QC, and interpolation. Exact historical bytes remain under `revisions/`; a segment identifies its immutable revision. `format.json` selects storage layout/retention, not scientific interpretation. The catalog is a rebuildable index. Relative paths must not escape through traversal, absolute paths, or symlinks.

Archive metadata identifies `icyseas-tas`, configuration version `0.1.0` or `0.2.0`, deployment UUID, name/platform, and UTC event-time reference. Instrument keys, device UUIDs, installation UUIDs, stream UUIDs, and channel keys must be unique and correctly qualified. Manufacturer, model, serial, and units may be unknown. Omitted units mean unknown, distinct from dimensionless `"1"`. Known hardware identity attributes must not change for an existing UUID; unknown attributes may be enriched. An installation cannot be reassigned to another device.

Provisional publisher identities must state that scope. A deterministic publisher UUID does not establish manufacturer, serial number, or physical device identity.

Records are identified by `(segment_uuid, record_id)`, samples by `(segment_uuid, sample_id)`. Acquisition numbers increase per stream independently of event-time order. Duplicate or out-of-order event timestamps never replace records.

## 2. Revisions and supported interpretation

A configuration digest is lowercase SHA-256 of exact TOML bytes, including whitespace/comments. The corresponding revision must exist before its records are committed. A segment has one revision and software processing version. Changing configuration seals active segments before new records use the new revision; reprocessing creates a separate archive.

CSV requires explicit field names; JSONL supports simple declarative paths; fixed-length binary supports bounded nonoverlapping fields; NMEA supports RMC/GGA. Expressions and executable parser/calibration code in configuration are prohibited. Types include float32/float64, signed/unsigned 8/16/32/64-bit integers, text, and numeric `_array` types. Without nonidentity calibration, native/output types must match exactly. Affine/polynomial output is explicitly float64 or float64_array.

Publisher-wide column definitions may apply to several historical files. A source-specific adapter must verify every file's schema and account for headers/blanks separately, rather than consuming a data row as a guessed header. `integrity_equal_fields` compares exported received/computed values; it does not recompute an unavailable original-frame checksum. Invalid source framing/checksums/fixes remain preserved with diagnostics and produce no scientific samples.

## 3. Time

Event/reception times are nullable signed 64-bit UTC Unix nanoseconds. Acquisition time is separate and controls rotation. ISO strings require an explicit offset and at most nine fractional digits. Numeric Unix source timestamps declare `s`, `ms`, `us`, or `ns`. Exact decimal conversion rejects sub-nanosecond precision; canonical epoch times must not pass through float seconds.

`timestamp_format="labview"` identifies decimal seconds since 1904-01-01. Explicit `timestamp_utc_offset_seconds=0` declares the standard UTC epoch interpretation. An absent offset preserves native text and leaves event time null. Conversion is `(native_seconds - 2082844800 - offset_seconds)*1e9`. An interpretation offset does not correct clock drift or acquisition latency. Filenames and nominal sample rates must not manufacture event timestamps.

Every record preserves native timestamp, sequence if available, clock/basis/uncertainty, event and reception times, acquisition identity/time, payload, provenance, parsing status, and diagnostics. Missing event time is a valid archival state. Time ranges use `[start,end)`; bounded time queries exclude null times. Unbounded record/observation queries may include them.

NMEA validates XOR checksums and fix status. RMC supplies a date with year pivot 80. GGA without dated context remains undated unless external absolute time is supplied. With dated context, choose the nearest day using a 12-hour rollover rule; only newer valid-fix times advance context. This cannot resolve ambiguous multi-day gaps. Leap seconds are unsupported.

## 4. Calibration

Identity, affine `[a,b]` (`a*x+b`), and constant-first polynomial coefficients are supported, elementwise for arrays. A calibration identifies device/channel binding, input/output units, revision, and optional `[valid_from,valid_until)` interval. A bounded calibration with missing/out-of-range event time yields a missing derived value, retaining native input and applicability diagnostics. Nonfinite results are missing. No calibration leaves native values unchanged and calibration revision null.

Compact rows retain typed native values. A cheap deterministic transform may be evaluated lazily only when applying the frozen calibration reproduces the original typed result exactly, including revision/applicability. Otherwise its distinct materialized value is retained. The row mode is 0 for unchanged, 1 for stored derived value, and 2 for verified lazy calibration. The reader rechecks revision applicability for mode 2. Calibration version, device binding, and source record remain traceable.

Unknown calibration and unknown units remain explicit. `physical=true` describes a source-documented physical quantity; it does not certify calibration. The real DPI CTD/scattering signals must not inherit synthetic demonstration units or coefficients.

## 5. Sample-local QC and gaps

V0.2 compact storage contains no per-observation QC flags, per-test rows, or QC history. A thin retrieval adapter derives QC from the immutable channel definition and returned value. Results expose individual flags/reasons and primary flag: 1 pass, 2 not evaluated, 3 suspect, 4 fail, 9 missing.

- Missing/null/nonfinite numeric values, empty numeric arrays, and arrays containing missing/nonfinite values receive 9. Present text and finite numeric values pass the missing test.
- Explicit `qc.status="not_evaluated"` adds scientific-review flag 2; passing a missing check alone must not imply validated science.
- Configured gross range fails outside inclusive fail bounds, otherwise suspects outside inclusive suspect bounds, otherwise passes. The configuration currently permits gross-range thresholds on scalar numeric channels; arrays receive missing checks. Missing input makes gross range not evaluated. Bounds must be supplied and scientifically reviewed; no thresholds are inferred.

Primary aggregation is 9, then 4, then 3, then 2, then 1. Flags/reasons are recomputed consistently through Python and HTTP; compact format validation checks that stored definitions equal the immutable TOML.

Rate-of-change and flatline QC are excluded from new compact processing. V0.1 segments retain their original stored temporal tests/results and are read without rewriting them. Configuration fields retained for compatibility do not activate temporal QC in compact retrieval.

Acquisition gaps are evaluated separately from sample QC. Evaluated responses include `data_gap`; unavailable values across configured maximum gaps, distances, or hold ages return explicit reasons and missing/gap semantics. An exact-only request with no sample does not establish a missed acquisition or justify a synthesized observation. A stale latest result retains its actual value and sample QC while marking it unusable; missing-gap flag 9 applies to absent evaluated values. Gap evaluation never inserts records, interpolates across a rejected gap, or infers clock corrections.

## 6. Compact SQLite live segments

One wide row represents one original acquisition event, with typed columns for that stream's channels. There are no per-channel sample tables or per-test QC tables. Shared metadata uses small dictionary tables; unusual metadata remains inline, keeping dictionaries bounded.

| Table | Role |
|---|---|
| `segment_meta` | One row: segment/stream/instrument/device/installation identities, revision, creation/acquisition start, sealed state, processing version |
| `compact_meta` | Format version, stream key, device binding, defaults, frozen channel definitions |
| `compact_channels` | Integer channel ID, channel key, native/output types |
| `compact_dictionary` | Shared record/source/sample metadata; not executable code |
| `compact_counters` | Transactional sample identity allocation |
| `records` | Original record ID/acquisition identity/times, native timestamp/sequence, payload or source byte reference, metadata references/overrides, source ordinal, per-channel typed values and sample IDs |

Each generated channel prefix `cN` has sample ID, native value, optional derived value, mode, and sample metadata. Scalar values use SQLite INTEGER/REAL/TEXT. Arrays retain packed little-endian standard-width numeric BLOBs; uint64 scalars use exactly eight little-endian bytes. Binary payloads are BLOBs. No hex/Base64 is stored as the native binary representation. Base64 is only an HTTP transport encoding.

Required live indexes cover event and reception time on records. SQLite foreign keys and integrity checks apply. Record and channel columns commit in one transaction. Explicit bounded batches reduce transaction/catalog overhead without holding a deployment in memory. Only one local writer is supported. Rotation uses acquisition time or size; event time may arrive late or out of order.

Live segments use WAL; sealing commits/checkpoints, produces a standalone file, verifies integrity, records a SHA-256 sidecar, and updates the catalog. A sealed file cannot depend on a WAL. Active segments have no immutable checksum. Recovery finishes interrupted checksum publication only after checking previously published catalog hashes.

Configuration v0.2 defaults to compact live storage. Existing v0.1 configurations default to legacy live storage; `storage_layout="compact"` or CLI `--storage-layout compact` opts in explicitly. Old configuration bytes are not rewritten to perform storage migration.

## 7. Sealed Parquet and source retention

`Archive.compact(new_destination, ...)` exports a separate archive and preserves its input. Standard Parquet with Zstandard stores the same typed event columns. Integer timestamp units remain ns; raw binary remains BINARY. Transparent footer metadata contains the small compact dictionaries/schema declarations and actual coverage/counts. Readers recreate only metadata in memory and read bounded row groups with time-statistic pruning. No proprietary data container is introduced. Optional PyArrow provides Parquet access.

The reference defaults are Zstandard level 3 and 300-second event-time row groups aligned to Unix-time buckets. Acquisition order must be preserved, including late events and duplicate/null times; groups may revisit a bucket. Empty time buckets must not manufacture observations. Time groups split at 65,536 rows, while null event times use separate groups of at most 4,096 rows. An explicit positive row count can replace time grouping. Record the selected policy in new Parquet metadata; older files without this optional policy field remain readable. These storage settings do not change scientific timing or sampling. Live segment defaults are one hour of acquisition time or 128 MiB, checked before each append.

Export writes a `.pending` output directory and temporary sealed files. Every physical SQLite/Parquet cell is compared before publication. SHA-256 sidecars and a rebuilt catalog accompany the output; final directory publication uses an atomic rename. Pending artifacts are not finalized segments. The input archive remains intact even after verified scratch representations in the new output are removed.

Retention modes make different promises:

| Mode | Preserved bytes | Retrieval |
|---|---|---|
| `source-reference` | Original source files once, including headers/blanks and ancillary files when supplied through `source_root`; manifest records original relative path, retained path, byte count, SHA-256 | Native records resolve verified byte-offset/length slices of archive-local originals; unmappable records remain inline |
| `inline` | Original record payloads and logical provenance; skipped headers/blanks and ancillary files are not promised | Native bytes are inline; storage-only retained paths are cleared after resolving any old references |

The source-reference converter must prove each byte slice equals the original record payload before removing its duplicate inline bytes. `sources_manifest.json` accounts for retained files. `--physical-line-ordinals` is an explicit verified DPI source-mapping option, not a universal assumption about multiline CSV. Do not automatically retain both full original files and all duplicate record payloads. Preserving a whole source file and preserving only its observation records are different capabilities and must be compared separately in benchmarks.

## 8. Legacy v0.1 storage compatibility

V0.1 SQLite uses separate `records`, `samples`, and `qc_results` tables. Records contain original payload/provenance/clock fields. Samples contain typed native/materialized values, source record, calibration revision, primary QC/evaluation state, and processing version. Each individual QC test has its own flag/reason row. Legacy indexes cover record event/reception times and `(channel_key,event_time_ns)` samples. Their full column declarations remain in `storage.SCHEMA` for legacy reading/writing.

Stored legacy QC, including causal rate/flatline history, remains authoritative for those segments. Mixed archives may contain legacy SQLite, compact SQLite, and sealed compact Parquet. Generic readers adapt each physical representation to the same logical record/observation interface. Storage conversion must retain IDs, acquisition ordering, all native/value/time/provenance information, and equivalent current-scoped scientific outputs; it must not silently reinterpret legacy temporal tests as new compact temporal processing.

## 9. Catalog, queries, and interfaces

`catalog.sqlite` indexes relative segment path/UUID, stream and instrument identities, revision, actual time coverage, counts, sealed state/checksum, and creation time. `rebuild-index` discovers SQLite and Parquet metadata; it does not recalibrate or rewrite scientific data. Missing/stale catalog entries are repairable; missing source/revision bytes are not repaired by an index.

Python, CLI, and stateless `/v1` HTTP share logical query semantics across formats. HTTP transport version remains `/v1`; it is independent of storage/configuration version. Endpoints are archive, channels, channel latest, records, observations, at, and series. Python returns native bytes; HTTP returns explicit Base64. Unknown channels return 404; malformed requests return 422.

Neighbor selection precedes QC filtering. Exact duplicate times select greatest acquisition number; nearest ties choose preceding. Rejected/missing immediate neighbors block interpolation rather than being removed. Default eligible flags are [1,2], but missing values remain unusable. Results carry value/units, requested/source times, record references, method/status, QC, `data_gap`, usability/reason, and age when applicable.

Methods are exact-only `none`; scalar linear/circular linear with required maximum bracket gap; nearest with required maximum distance; previous with required maximum hold age. Linear never extrapolates. Arrays/text permit selection methods only. Linear/circular/nearest do not bridge mismatched configuration revisions; previous uses its source revision. Latest chooses the actual latest observation at/before `as_of`, preserves failure/missing values, and applies configured freshness without searching for an older passing value.

Ranges are half-open. Series grids are `start+k*step_ns < end`, with positive integral-ns spacing. Requests allow at most 10,000 rows/evaluated cells. Missing exact samples or disallowed interpolation return explicit unavailable results, not zeros or invented observations.

## 10. Validation and scientific acceptance

Validation checks revision hashes/identities, compact definitions against frozen TOML, SQLite integrity/foreign keys, channel/type/calibration references, integer times/clock identity, source hashes/byte bounds/manifests, invalid-record/sample separation, binary widths/finite values, duplicate IDs/acquisitions, sealed sidecars/WAL independence, Parquet physical coverage/counts, and catalog references. Compact QC is derived; legacy stored QC aggregation remains checked. Validation streams data or uses SQL checks with bounded memory.

A separate full preservation audit compares all baseline/candidate logical records and samples, IDs, native/derived values, timestamps, calibration/QC outputs/reasons, provenance, generic query results, and source reconstruction hashes. Structural validation alone is not complete migration reconciliation.

Scientific acceptance still requires review of units, calibration certificates, limits, clock origin/accuracy, and intended interpolation. The DPI reference registry deliberately leaves undocumented quantities uncalibrated and unknown, uses explicit LabVIEW epoch interpretation without drift correction, and disables interpolation. Storage savings do not establish scientific accuracy or approval of a normative v0.2 release.
