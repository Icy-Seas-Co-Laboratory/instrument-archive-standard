# TAS storage analysis: SKQ202210S-Transect8

The existing archive occupies **12,563,949,836 bytes**, compared with **536,681,383 source bytes** (23.410×). These are recursive logical file sizes, including filesystem metadata files; they are not disk-allocation estimates. All originals and the baseline were inspected read-only.

The accompanying `diagnosis.json` contains every source/archive relative filename, exact byte count, SHA-256, compression-magic result, and every segment's SQLite page accounting.

## Physical file components

| Component | Bytes |
|---|---:|
| metadata_configuration_manifests | 118,121 |
| catalog_sqlite | 90,112 |
| retained_sources | 536,669,091 |
| segment_sqlite | 12,027,072,512 |

## Record and observation populations

There are 4,812,716 original instrument sampling events, 25,750,239 materialized channel samples, and 51,500,478 individual QC rows. Of the channel samples, 24,363,752 are numeric and 1,629,593 have `physical=true` in the registry. A multi-field instrument event is not a single physical channel observation; engineering values and wavelength attributes are separately labeled in the registry. Undocumented units or calibration remain undocumented.

| Stream | Events | Channel samples | Numeric samples | Physical=true samples | SQLite bytes | Bytes/event |
|---|---:|---:|---:|---:|---:|---:|
| `ad1216.01.samples` | 49,877 | 299,262 | 199,508 | 199,508 | 139,243,520 | 2791.7 |
| `altimeter.01.samples` | 282,156 | 282,156 | 282,156 | 0 | 270,802,944 | 959.8 |
| `ctd.01.samples` | 1,604,960 | 9,629,760 | 9,629,760 | 0 | 4,311,896,064 | 2686.6 |
| `ctd.02.samples` | 1,604,451 | 9,626,706 | 9,626,706 | 0 | 4,310,523,904 | 2686.6 |
| `flowmeter.01.samples` | 800,413 | 1,600,826 | 1,600,826 | 0 | 1,133,502,464 | 1416.1 |
| `fluorometer.01.samples` | 88,515 | 531,090 | 531,090 | 0 | 256,032,768 | 2892.5 |
| `fluorometer.02.samples` | 88,351 | 530,106 | 530,106 | 265,053 | 250,302,464 | 2833.0 |
| `gps.01.samples` | 99,821 | 1,696,957 | 798,568 | 0 | 632,012,800 | 6331.5 |
| `inclinometer.01.samples` | 194,172 | 1,553,376 | 1,165,032 | 1,165,032 | 722,755,584 | 3722.2 |

## SQLite allocated pages

| Table or index | Allocated bytes | Within-page unused bytes |
|---|---:|---:|
| `records` | 3,302,174,720 | 143,404,426 |
| `samples` | 2,623,111,168 | 30,405,777 |
| `qc_results` | 2,451,136,512 | 28,169,508 |
| `sqlite_autoindex_qc_results_1` | 1,464,889,344 | 182,318,247 |
| `samples_channel_time` | 1,065,357,312 | 114,075,266 |
| `sqlite_autoindex_samples_1` | 919,060,480 | 114,460,169 |
| `records_event_time` | 90,943,488 | 11,788,906 |
| `sqlite_autoindex_records_1` | 62,775,296 | 8,062,873 |
| `records_receive_time` | 46,456,832 | 5,934,310 |
| `segment_meta` | 389,120 | 362,667 |
| `sqlite_autoindex_segment_meta_1` | 389,120 | 384,370 |
| `sqlite_schema` | 389,120 | 158,935 |

Freelist bytes: 0. WAL/SHM/journal bytes: 0. Within-page unused bytes are already included in allocated bytes and must not be added to total archive size.

## Payload duplication and repeated metadata

Native record payloads total 536,662,864 bytes. Retained source files occupy 536,669,091 bytes; 576 of these files are byte-identical source copies totaling 536,669,091 bytes. The CSV data bytes are therefore represented in both native record payloads and retained original files. Headers and blank lines are additional preserved source content, not instrument observations.

| Repeated logical column | Bytes |
|---|---:|
| `records.record_id` | 23,111,673 |
| `records.acquisition_number` | 29,159,196 |
| `records.acquisition_time_ns` | 91,441,604 |
| `records.event_time_ns` | 91,441,604 |
| `records.receive_time_ns` | 0 |
| `records.source_timestamp` | 100,343,896 |
| `records.clock_id` | 173,257,776 |
| `records.timestamp_basis` | 52,939,876 |
| `records.source_provenance` | 2,030,125,527 |
| `records.parsing_status` | 9,625,432 |
| `records.diagnostics` | 9,625,432 |
| `samples.sample_id` | 144,282,339 |
| `samples.record_id` | 122,425,822 |
| `samples.event_time_ns` | 489,254,541 |
| `samples.channel_key` | 487,729,868 |
| `samples.value_type` | 170,368,884 |
| `samples.native_type` | 170,368,884 |
| `samples.qc_evaluation_state` | 334,753,107 |
| `samples.calibration_revision` | 0 |
| `samples.processing_version` | 128,751,195 |
| `samples.value_integer` | 9,143,523 |
| `samples.value_real` | 163,657,577 |
| `samples.value_text` | 4,086,964 |
| `samples.value_blob` | 0 |
| `samples.native_integer` | 9,143,523 |
| `samples.native_real` | 163,657,577 |
| `samples.native_text` | 4,086,964 |
| `samples.native_blob` | 0 |
| `qc_results.test_identifier` | 618,005,736 |
| `qc_results.reason` | 1,055,759,799 |

Exactly 25,750,239 sample rows store identical native and materialized value representations, and 25,750,239 sample rows repeat nonnull event timestamps. This deployment applies no calibration transforms, so those duplicate value copies add no scientific information.

Logical column lengths are measured separately from page allocation. They show repeated content but do not include SQLite field/row headers or index copies; their sum must not be treated as another physical storage component.

The expansion comes from the measured combination of a wide record table containing repeated provenance JSON and raw payloads, per-channel rows repeating identity/type/timestamp information and native/materialized value representations, two QC rows per channel sample, and indexes over those expanded row populations. Retaining source files adds another exact copy of native CSV data. The measured freelist and within-page unused space show whether vacuuming alone could address the overhead; they do not remove repeated logical information.

For the optimized design, QC is evaluated by the retrieval adapter from the immutable configuration rather than stored as repeated observation/test rows. Missing and configured single-value range checks can be reproduced without temporal history; true acquisition gaps are a separate timing diagnostic. No rate-of-change or flatline procedures are added by this storage optimization. Equivalence checks compare the resulting logical flags and test reasons against the baseline's stored QC; dropping stored QC rows does not authorize different scientific outputs or undocumented thresholds.

Compression detection checks gzip, Zstandard, bzip2, xz, and ZIP magic independently of suffixes. Source CSV files have no detected compression wrapper. This evaluation preserves all baseline files and creates candidate archives separately.
