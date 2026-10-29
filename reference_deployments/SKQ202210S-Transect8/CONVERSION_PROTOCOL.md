# Reconstructing the reference archive

The source directory is read-only. All profiling, conversion, tests, and reconciliation run locally; no source material is uploaded and no external service is required. The existing development environment from the MVP is sufficient. Run commands from the TAS repository root, using a **new output directory** for each conversion. Conversion refuses to overwrite an archive.

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m icyseas_telemetry.dpi_convert \
  --source /Users/tbkelly/Documents/DPI/sensor/SKQ202210S-Transect8 \
  --output /tmp/tas-skq-reference \
  --time-reference labview-utc \
  --batch-size 1000

.venv/bin/tas validate /tmp/tas-skq-reference/archive
.venv/bin/tas inspect /tmp/tas-skq-reference/archive
.venv/bin/tas channels /tmp/tas-skq-reference/archive
.venv/bin/tas query /tmp/tas-skq-reference/archive \
  --channel ctd.01.temperature \
  --start 2022-07-22T02:24:00Z --end 2022-07-22T02:24:01Z
.venv/bin/tas serve /tmp/tas-skq-reference/archive
```

The checked reference output in this repository is `reference_deployments/SKQ202210S-Transect8/`; its `archive/` is excluded from version control because it contains the retained source dataset and large derived databases. Human reports and machine assessment evidence remain outside the archive. The archive itself has only relative source paths and can be copied independently.

## Clock declaration

`--time-reference labview-utc` is an explicit interpretation of the first-column timestamp family identified by the user and corroborated by GPS time-of-day. Decimal source seconds are normalized by:

```
event_time_ns = (native_LabVIEW_seconds - 2082844800) * 1000000000
```

The arithmetic is exact decimal arithmetic and rejects sub-nanosecond results. Native timestamp spelling remains intact in `records.source_timestamp` and `records.native_payload`. UTC epoch normalization does not establish acquisition-clock accuracy. No eight-hour filename correction, GPS bias/drift correction, reception timestamp, or nominal-rate timestamp is introduced. The observed several-second GPS residual includes unknown transport delay and source-clock disagreement. Image timing is unavailable.

Omit `--time-reference` to produce an archive with unresolved UTC: source timestamp and typed values remain accessible, while `event_time_ns` remains null. That archive supports raw/record-order access but cannot produce absolute-time synchronization. Do not substitute filename times.

## Reproducible stages

1. `dpi_profile.profile_source` recursively hashes every file and scans every CSV logical record. SQLite temporary tables bound profiling memory while measuring exact intervals, duplicates, and distributions. `inventory.json`, `schemas.json`, and `timing.json` contain full evidence; profile reports explain it.
2. `dpi_registry` maps exact verified publisher-wide headers to canonical field names. A file does not need to repeat its header. Every file's headers and data widths are checked; unreviewed schemas fail visibly before scientific data are written. Physical device identities are unavailable, so deterministic deployment/publisher UUID5 placeholders are explicitly labeled.
3. A single complete `instruments.toml` declares all observed publishers and native channels. Unknown units/manufacturer/model remain null. No calibration or unit conversion is applied. Scientific QC is not evaluated (2), with missing values flagged 9. Exported received/computed fields are compared for equality; original hardware checksum verification is impossible without original frames.
4. Every telemetry file is retained under its SHA-256-prefixed filename. Header and blank records remain in these exact originals; they do not become observations. Every data record is passed as original bytes to the same parser/calibration/QC/storage pipeline used by live appends. Provenance identifies publisher-relative path, physical line ordinal, original hash, retained path, and mapping version.
5. Batches of 1,000 source logical records commit with `ArchiveWriter.batch()`. Pending writes are invisible to readers until commit. Rotation commits preceding segments; a failure rolls back pending records, closes writer state, and must be reported. Rerun to a fresh output directory after interruption; this converter does not append blindly to partial outputs.
6. Finalize all segments, checkpoint WAL, validate SQLite integrity, publish checksums, and index actual event-time coverage. No active database is described as immutable.
7. `reconcile` independently rereads **all original records** and compares source/retained file hashes, payload bytes and order, source ordinals, exact timestamp text and normalized times, every typed channel value, sample count, QC, and coverage. It separately runs general archive validation. `reconciliation.json` and `VALIDATION_REPORT.md` record pass/fail; SQLite files alone do not establish completion.

Scientific reproducibility is assessed through source hashes and normalized record/value digests. Segment UUIDs and ingestion/creation times are new on each run, so regenerated SQLite file checksums need not be identical; the decoded scientific products must agree.

The current source has 576 telemetry files, 4,812,716 data records, 53 headers, and 523 blank records, plus one nontelemetry `.DS_Store`. The latter is inventoried and explicitly excluded. No hardware binary frames, complete NMEA sentences, calibration certificates, application event logs, or image timestamp records were found.

## Reconciliation and API/copy checks

Reconciliation can be rerun without rewriting the archive:

```sh
.venv/bin/python -m icyseas_telemetry.dpi_convert \
  --source /Users/tbkelly/Documents/DPI/sensor/SKQ202210S-Transect8 \
  --output reference_deployments/SKQ202210S-Transect8 \
  --reconcile-only
```

The source-derived automated tests use tiny verbatim records and temporary source trees. They include rollover files, duplicate timestamps, null scientific metadata, unresolved clocks, source-hash/provenance corruption, half-open windows, and HTTP response validation. Large real data are not required to run the unit suite.

`dpi_checks.run_checks` verifies direct and HTTP queries against actual discovered coverage; `dpi_checks.verify_copy` makes an independent sealed copy and verifies it while the original archive path is temporarily unavailable. The checked run records these results in `query_checks.json` and `copy_checks.json`. Run them after reconciliation and sealing:

```sh
.venv/bin/python - <<'PYCODE'
from pathlib import Path
from icyseas_telemetry.dpi_checks import run_checks, verify_copy
output = Path('reference_deployments/SKQ202210S-Transect8')
assert run_checks(output / 'archive', output)['passed']
assert verify_copy(output / 'archive', output)['passed']
PYCODE
```

To rebuild a lost catalog, run `tas rebuild-index <archive-directory>`; it reconstructs an index without altering segment bytes. Do not delete source files, configuration revisions, or checksum sidecars. Seal before copying. Live WAL access over a network filesystem is not supported.

## Scientific acceptance boundary

A source-reconciled archive preserves reported data; it does not validate undocumented metrology. Queries expose **recorded CTD temperature**, not a demonstrated traceably calibrated product. Units, serial associations, calibration certificates, and appropriate scientific QC need domain review. Exact-only synchronized or 1 Hz requests return unavailable values when timestamps do not match. Do not enable interpolation by converting observed sample rates into unreviewed gap limits.
