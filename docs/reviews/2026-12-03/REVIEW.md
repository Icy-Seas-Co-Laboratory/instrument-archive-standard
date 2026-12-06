# TAS publisher timing and Pelagia compatibility review

Review date: 2026-12-03. TAS commit: `fcc467fb470c6480ad56380cb542fb6657fe971c`. Pelagia checkout: `dbfdd69`.

TAS is a sound foundation for preserving and querying publisher measurements. Its exact decimal timestamp conversion and compact storage passed the checks below. The immediate work should address publisher schema variants, an explicit system-clock model, and a separate GPS offset product. A shared deployment directory can bring TAS telemetry and Pelagia Interchange images together while preserving each format's existing readers and integrity rules.

The intended analysis should match publisher observations and AVI frames in their original system-clock domain, then apply an accepted GPS correction to the matched results at the end. Correctly interpreting the LabVIEW epoch does not establish that the computer clock was synchronized to GPS.

## Timestamp verification

The supplied archive contains 2,338 non-hidden files totaling 11,692,897,987 bytes across ten top-level collections. Publisher directories occur in SKQJ22 and SKQS22. The focused scan covered all 1,441 CSV files for the nine publishers recognized by TAS, totaling **9,641,365 numeric telemetry rows**. Another 504 CSV files under publisher directories were inventoried separately; these include camera, application, and chart logs and were not interpreted as ordinary telemetry. Other instrument formats were sampled during initial discovery but are outside the priority scope of this review.

| Check | SKQJ22 | SKQS22 |
| --- | ---: | ---: |
| Recognized telemetry files | 580 | 861 |
| Numeric telemetry rows | 4,789,223 | 4,852,142 |
| LabVIEW conversion discrepancies | 0 | 0 |
| Invalid numeric timestamp tokens | 0 | 0 |
| Backward timestamp steps within files | 0 | 0 |
| Adjacent duplicate timestamps within files | 0 | 0 |
| Data rows incompatible with the current publisher schema | 0 | 37,198 |
| GPS observation pairs | 96,881 | 101,396 |

The independent conversion used integer parsing of the original decimal token and an epoch difference calculated from the 1904 and 1970 calendar dates:

```text
system_time_ns = (whole_labview_seconds - 2082844800) * 1000000000
                 + fractional_decimal_digits_padded_to_9_places
```

Every numeric timestamp was compared with `timeutil.labview_ns`, without a float intermediary. All matched exactly. Across filename-sorted file boundaries within each publisher, the scan also found no backward steps or duplicate boundary timestamps. These are checks of the recorded chronology, not proof that a clock was accurate or that acquisitions were never missed.

The production parser was additionally probed on 2,798 rows covering observed widths in each data-bearing file, periodic rows, and final compatible rows. Compatible-schema timestamps and original timestamp text matched the independent result. This is a full timestamp-token scan with sampled full-parser verification, rather than a claim that every field in every row was reconciled through ingestion.

A separate storage exercise imported **430 real rows from 54 source files** into temporary compact SQLite archives, exported them to Parquet, validated both representations, and checked Python and HTTP retrieval with an integer-preserving JSON decoder. Raw bytes, compatible-schema timestamps, and native timestamp text survived exactly. Eight sampled rows from the unsupported inclinometer variant remained retained invalid records with null parsed event time, as expected from the current parser.

Evidence: [publisher timestamp audit](publisher-timestamp-audit.json), [storage roundtrip audit](storage-roundtrip-audit.json). The publisher audit includes per-file SHA-256 hashes, framing counts, widths, timestamp coverage, and probe counts. Source file sizes and modification times remained unchanged during the scan.

## Findings requiring attention

### The early SKQS22 inclinometer schema is incompatible

Twenty-two SKQS22 inclinometer files contain **37,198 ten-field data rows under a nine-field header**. The extra field is populated, not an empty trailing delimiter. The current nine-field mapping rejects these rows before extracting their timestamp or measurements. Their original bytes remain available, but they cannot participate in normal timestamp queries through that mapping.

For example, the second row of `SKQS22/publishers/Inclinometer Publisher/Inclinometer Publisher-2022-04-05 10-57-00.859.csv` begins with `3732029820.90818882` and has ten fields. The first field converts exactly to system-clock representation `2022-04-05T18:57:00.908188820Z`; the existing parser instead reports `expected 9 CSV fields, received 10`.

Introduce a reviewed publisher schema version for this variant. Preserve all ten fields and the original header, and label unidentified fields explicitly until their meanings are established. Do not shift columns into the nine-field schema or assign plausible sensor names without evidence. Import preflight should report affected files and row counts before a long conversion starts.

Relevant implementation: [CSV width validation](../../../src/icyseas_telemetry/parsers.py), [DPI registry](../../../src/icyseas_telemetry/dpi_registry.py), [conversion preflight](../../../src/icyseas_telemetry/dpi_convert.py).

### Some GPS records are frozen or replayed references

Five early SKQS22 GPS files contain **13,734 rows** repeating GPS time `134658.00` while the LabVIEW computer clock advances. Sampled position and other GGA fields also repeat. The files span April 5 and April 12 local filename dates. A nonzero reported fix quality does not make a frozen exported timestamp a usable clock reference.

Computing an offset from these rows produces changing differences of several hours. Those differences must not be interpreted as demonstrated computer drift or applied to telemetry or images. Detect stale GPS time explicitly and retain it as evidence with an unsuitable-reference status.

The separate offset export flags a repeated GPS time-of-day spanning more than five seconds within a file as `frozen_reference`. Five seconds is a visible diagnostic threshold for this assessment, not an approved scientific acceptance rule. All other pairs remain `unreviewed_pair`.

Evidence: [GPS clock audit](gps-clock-audit.json), [candidate export definitions and counts](clock-offset-candidates.json).

### The computer and GPS relationship varies across recording periods

For the advancing SKQJ22 GPS observations, the computer-minus-GPS difference begins near +1.195 seconds and reaches about +1.867 seconds before a recording gap. The next recording period begins near +0.272 seconds and later reaches about +0.585 seconds. The gap prevents locating the time or cause of that change. It should be a model boundary, not a span across which an offset is interpolated automatically.

For an exact example:

```text
File: GPS Publisher-2022-07-11 21-01-43.904.csv, source line 2
Original LabVIEW text:       3740446904.66475105
Normalized computer time:   2022-07-12T05:01:44.664751050Z
Exported GPS time of day:    050143.47
Computer minus GPS phase:   +1.194751050 s
GPS minus computer phase:   -1.194751050 s
```

The filename label is eight hours behind the normalized computer representation, plus approximately 0.761 seconds between that file label and its first row. Other files have different startup differences. A filename is a logger/file creation marker and cannot substitute for an individual acquisition timestamp.

These paired differences include receiver, transmission, and software timing effects. They do not identify oscillator drift alone, prove a random walk, or establish a universal latency for other instruments. GGA supplies time-of-day without a date. The calculated phase is therefore modulo one day; a whole-day displacement remains unresolved without independent date evidence.

The user's July 21 example is outside the July 11–14 local filename interval of the supplied SKQJ22 GPS files. Its reported roughly 80-minute offset cannot be confirmed from this archive. It should be checked against its original numeric LabVIEW token and GPS row before becoming a clock model.

### AVI frame times need an explicit interchange mapping

Pelagia Interchange already has `timestamp_ns`, `source_timestamp_ns`, `timestamp_source`, `clock_source`, `utc_conversion`, synchronization, offset, drift, and precision fields. However, the current video import paths call `builder.add_frame` without per-frame `timestamp_ns` or `source_timestamp_ns`. The pipeline also supplies no per-frame timestamp. Source creation metadata is not a preserved acquisition timestamp for every frame.

This blocks automatic timestamp joins even if TAS timestamps are correct. Supply a frame-to-system-time mapping from the original timestamp evidence, retaining AVI/frame identity and the basis for each value. Distinguish explicit timestamps from reconstruction using PTS or a start anchor and frame rate. PTS alone is relative media time; filename start plus nominal frame rate is a reconstructed clock model with its own assumptions.

Do not GPS-correct these source frame timestamps during import. Confirm that the AVI and publisher timestamps refer to the same computer clock, or preserve separate clock identities and an explicit relationship between them.

Relevant sibling-repository paths: `pelagia_interchange/models.py:145`, `pipeline.py:226`, `ingestion.py:413`, and the native format specification in `docs/interchange-specification.md`.

### Import and setup still need simplification

The specialized DPI conversion assumes only its nine known publishers. A whole `publishers/` directory also contains camera and application logs; these need explicit classification and retention rather than an unmapped-schema failure or a guessed telemetry schema.

The DPI registry generator still emits configuration version `0.1.0`, and its converter creates an archive without a compact-storage override. That path therefore selects legacy storage despite TAS 0.2 being the current package. The existing v0.1 pilot measured 23.41 times source size, while the committed optimized Parquet pilot measured about 1.61 times source size with complete originals. These historical measurements are not forecasts for this new archive. Make compact storage an explicit default for new conversion workflows while keeping old fixture configurations readable.

Ordinary CLI `tas ingest` calls `writer.ingest` without a batch context. The method appends each record, so this path commits individually. Explorer instead batches a whole source file. Add bounded, checkpointed batches shared by CLI and Explorer, plus durable per-file progress and resumable import identities. Explorer currently marks interrupted jobs explicitly but does not resume them. A new user also needs a single documented launcher instead of three setup terminals.

Use a preflight screen showing publisher/schema groups, unknown logs, clock interpretation, retained-source policy, expected output, and blocked files. Present timed, untimed, rejected, and scientifically unevaluated counts separately. Structural validation can correctly pass an archive containing retained rejected records; the interface should make its usable measurement coverage clear.

## Proposed time contract

Preserve these distinct concepts:

| Quantity | Meaning and handling |
| --- | --- |
| Native publisher timestamp | Original decimal text and raw record bytes; immutable |
| System time | Exact epoch-normalized computer timestamp used for publisher/AVI joins; no GPS correction |
| GPS observation | Original GGA time-of-day and provenance; absolute date established separately |
| Observed clock offset | A separate derived series with system time as its independent coordinate |
| Corrected analysis time | A product created only when the selected offset model is applied externally at the end |

Once an absolute GPS date is established, use an additive sign convention:

```text
gps_minus_system_ns = gps_time_ns - system_time_ns
gps_time_ns = system_time_ns + gps_minus_system_ns
```

Do not put this changing offset into `timestamp_utc_offset_seconds`. That parser setting declares a clock representation/timezone interpretation and is integer seconds. A measured GPS offset is a separate, potentially subsecond, time-dependent relationship.

The offset can be represented by a normal TAS stream with an `int64` channel in nanoseconds, using system time for its event coordinate. Its configuration or companion metadata should identify the source and target clocks, deployment and clock segment, sign, method/version, evidence record IDs, known limitations, and whether any offset has been applied. Keep actual observed offsets separate from fitted or smoothed models.

Each accepted model needs explicit start/end applicability, gap limits, evidence and rejection rules, interpolation policy, and uncertainty status. Leave uncertainty unknown where unsupported. Do not extrapolate through missing GPS periods, frozen output, computer restarts, or discontinuities. Keep the model independent of measurement QC: a finite numeric value can pass a missing-value check while its GPS reference is unusable.

The supplied [compressed CSV](clock-offset-candidates.csv.gz) contains **198,277 observed GPS/computer pairs**, including the 13,734 flagged frozen-reference rows. The field is deliberately named `gps_minus_system_time_of_day_ns`: it has not been promoted to an absolute GPS correction. It includes source relative path, line number, file SHA-256, native LabVIEW text, exact system ns, GGA time-of-day, and reference status. Its phase range is `[-12 h, 12 h)`. Read integer ns columns as integers or strings, never floating point. No candidate is an approved clock model.

## Compatibility with Pelagia Interchange

Both projects favor inspectable standard formats, immutable finalized payloads, UUID identities, explicit provenance, original timestamps, and SHA-256 integrity. Their physical schemas should remain specialized: TAS wide telemetry rows and Parquet are useful for measurements; Pelagia's image BLOB shards are useful for retained encoded images.

Use a proposed neutral deployment package containing independent components:

```text
deployment/
  deployment.json
  metadata.toml
  history.jsonl
  checksums.sha256
  telemetry/                 # ordinary TAS archive
  images/                    # ordinary Pelagia Interchange package
  analysis/clock-models/     # separately versioned offsets and accepted models
  documents/                 # additional deployment evidence
```

The outer inventory should identify component type, exact format version, relative path, component identity, deployment identity, and a defined component hash target. Component manifests and checksums remain authoritative within their own roots. The outer checksum inventory should exclude itself and be regenerated after outer history/metadata edits. Finalize the outer package only after its components are sealed and independently validated.

Map TAS deployment/device/installation/stream UUIDs to image dataset/deployment/instrument/stream identities explicitly. A dataset UUID is not automatically a deployment UUID, and a publisher placeholder is not a verified sensor serial identity. Declare which clock identities are shared rather than inferring this from similar names or overlapping dates.

Keep each component self-contained; moving originals into a shared parent and introducing `../` references would violate containment assumptions. Within the current formats, preserve source ownership under the relevant component and link evidence by identifiers/hashes. A shared external object store would require a separate, versioned portability contract.

Reconcile query conventions in an adapter: TAS uses half-open time intervals; Pelagia frame/timestamp ranges are inclusive. A single neutral reader should expose a documented convention and translate boundaries without rewriting either format. Normalize browser-facing ns transport too: Explorer already uses decimal strings, while the `/v1` API emits JSON integers that ordinary JavaScript JSON parsing cannot preserve exactly.

Build the shared package and reader first. A single physical database or a required dependency from `pelagia_interchange` onto TAS is unnecessary. Pelagia Interchange should retain its standard-library-only runtime.

## Recommended implementation order

1. **Publisher correctness:** add the ten-field inclinometer profile after field review; classify ancillary publisher logs; make new imports compact and use bounded resumable batches. Acceptance: account for every source row/file and show every unsupported variant before writing a deployment.
2. **Clock evidence:** add a first-class clock-reference stream and diagnostics for frozen GPS, gaps, and changes between recording periods. Preserve system time for all ordinary joins. Acceptance: exactly reproduce source timestamps, preserve raw evidence, and never apply or bridge an offset implicitly.
3. **AVI timing:** preserve or reconstruct per-frame system-time mappings in Pelagia Interchange with explicit provenance and clock identity. Acceptance: match known frame/publisher pairs in system time and retain the inputs needed to reproduce that match.
4. **Deployment package:** implement the outer inventory and identity mapping, then a small reader that opens telemetry and images together. Acceptance: relocate the directory, validate both components, select a system-time window, and retrieve images plus telemetry with provenance.
5. **User workflow:** one launcher and a guided scan → review → build/resume → explore/export flow. Show clock status and offset evidence beside plots, with final GPS correction as an explicit analysis/export action.

## Validation and reproduction

The current checkout passed **355 Python tests**, Explorer type checking with zero errors/warnings, lint, **33 frontend unit tests**, production build, and **19 browser end-to-end tests**. The Python run reported one FastAPI/Starlette test-client deprecation warning. Browser tests rewrote tracked screenshots as a side effect; those generated changes were restored.

The full publisher scan took about 96 seconds on this machine. This is one observed audit run, not a promised ingestion rate. The full archive was not converted; storage preservation checks used the documented 430-row sample. No AVI files were included in the publisher scan, so actual frame-time extraction and cross-modal synchronization remain unverified.

The scripts beside this review reproduce the evidence into a separate output directory using the installed TAS environment:

```sh
SOURCE="$HOME/Desktop/Data Logs"
RESULTS="/tmp/tas-publisher-review"
.venv/bin/python docs/reviews/2026-12-03/scan_timestamps.py "$SOURCE" "$RESULTS"
.venv/bin/python docs/reviews/2026-12-03/analyze_gps.py "$SOURCE" "$RESULTS"
.venv/bin/python docs/reviews/2026-12-03/check_roundtrip.py "$SOURCE" "$RESULTS"
.venv/bin/python docs/reviews/2026-12-03/export_offset_candidates.py "$SOURCE" "$RESULTS"
```

These are assessment scripts for the supplied two publisher collections, not a new stable TAS API. They read source files and write only outside the source tree. The committed timestamp JSON omits bulky residual histograms that are recomputed by the scan; counts and per-file hashes provide the comparison points. The GPS audit contains raw phase statistics including frozen references, so those aggregate values are diagnostics rather than accepted corrections. The candidate CSV explicitly identifies the frozen runs.
