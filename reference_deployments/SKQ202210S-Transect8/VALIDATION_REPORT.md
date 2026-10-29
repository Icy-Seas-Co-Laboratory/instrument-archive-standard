# Validation report

Full source reconciliation: **PASSED**.

Compared all 4,812,716 data records and 25,750,239 typed samples across 9 publisher streams.
Raw record bytes, order, timestamps, values, channel identities and QC flags were compared through length-delimited SHA-256 digests from independent source and archive scans.
Native quantities are copied without scientific calibration; no undocumented coefficients, unit conversions, or clock bias correction were applied.

Time interpretation: `labview-utc`. LabVIEW epoch normalization is explicit when selected; clock accuracy and image synchronization are not established. See timing.json for any available independent clock comparisons.

| Stream | Records | Samples | Reconciliation |
|---|---:|---:|---|
| ad1216.01.samples | 49,877 | 299,262 | pass |
| altimeter.01.samples | 282,156 | 282,156 | pass |
| ctd.01.samples | 1,604,960 | 9,629,760 | pass |
| ctd.02.samples | 1,604,451 | 9,626,706 | pass |
| flowmeter.01.samples | 800,413 | 1,600,826 | pass |
| fluorometer.01.samples | 88,515 | 531,090 | pass |
| fluorometer.02.samples | 88,351 | 530,106 | pass |
| gps.01.samples | 99,821 | 1,696,957 | pass |
| inclinometer.01.samples | 194,172 | 1,553,376 | pass |

576 telemetry originals were copied, including headers and blank lines. Every retained original passed its source hash comparison. The 53 headers and 523 blank records are intentionally not scientific observations. Nontelemetry metadata exclusions are listed in conversion.json.

## Errors

None.

## Scope and unresolved science

The exported publisher CSVs are the native sources available here; original hardware binary frames and complete NMEA sentences are absent. Manufacturer, model, serial, calibration certificates, most units, scientific QC thresholds, and image timestamps are unavailable. UUIDs are reproducible publisher placeholders, not verified physical-device identities.
Scientific QC is explicitly not evaluated (flag 2); missing values receive 9. Exported received/computed checksums are compared for equality, not recomputed from unavailable frames. Interpolation is exact-only pending domain review. Requests for calibrated temperature or validated 1 Hz resampling cannot yet be scientifically supported.

Machine evidence: `inventory.json`, `schemas.json`, `timing.json`, `conversion.json`, `reconciliation.json`. General archive validation is included in reconciliation.json.

## Operational verification

- Automated suite: **171 passed** on Python 3.14; one upstream Starlette/httpx deprecation warning.
- Every one of the 576 telemetry files and the excluded metadata file matched its inventoried source SHA-256. All source records were accounted for; no original source data were modified.
- Direct Python and all seven HTTP endpoints passed source-backed checks over discovered real coverage. Exact-only synchronization and 1 Hz requests correctly returned unavailable results off the native timestamps.
- Installed CLI inspect, channels, and time-window query commands passed against this archive; the one-second CTD example returned 16 observations.
- A complete independent APFS clone was validated while the original archive path was unavailable. All 95 segments validated with no warnings; the cloned catalog was deleted and rebuilt, and copied queries still agreed. The original archive path was restored. No external instrument application or metadata service was required.
- The seven-cell companion analysis notebook was executed after successful reconciliation, and saved outputs include the final pass result.

Machine receipts: `query_checks.json`, `copy_checks.json`, `cli_checks.json`, and `scale_checks.json`. The complete archive is 12,563,949,836 bytes (12.56 GB) including retained telemetry originals, about 23.41 times source size. Conversion took 855.484 seconds on this machine. These measurements describe this run, not a general performance guarantee.
