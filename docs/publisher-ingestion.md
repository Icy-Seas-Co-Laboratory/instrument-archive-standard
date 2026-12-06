# Import publisher logs

Use the publisher workflow to preserve a complete acquisition folder, review its layouts and timestamps, build a compact archive, and compare the result with every source record. It supports the DPI publishers represented by the SKQJ22 and SKQS22 reference collections.

The [milestone acceptance report](reviews/2026-12-03/milestone-acceptance/RESULTS.md) records full SQLite/Parquet reconciliation, interruption recovery, portability checks, and their source snapshot scope.

Python 3.11 or newer is required. Install Parquet support when creating sealed Parquet snapshots:

```sh
python -m pip install -e '.[parquet]'
tas publishers --help
```

## In Explorer

On Ingestion, choose **Choose source logs folder…** and navigate to the deployment's publisher folder, including a folder on another drive. The source tree is scoped to that selected folder and its subfolders. Originals remain in place. Folder changes wait for active imports to finish.

Open Import publisher logs and leave **Publisher directory** blank to scan the selected source folder itself. Alternatively enter one of its subfolders. Choose the recorded clock interpretation, run preflight, review every publisher tab, then build the verified archive. Selecting a different source folder clears the previous preflight; a preflight from another source root cannot be reused even if filenames match.

The folder chooser is available in the desktop app and local launcher. A browser connected to a fixed-root service browses that service's configured files; it does not gain access to the browser computer's filesystem.

## Preflight before building

Point to a folder containing the publisher subdirectories. Keep all output outside that source folder:

```sh
tas publishers preflight /data/SKQJ22/publishers \
  --time-reference labview-system \
  --output /work/SKQJ22-preflight.json
```

Preflight reads every telemetry row and hashes every source file. The JSON report separates parsed acquisitions, retained rejected records, invalid fields, missing fields, untimed records, framing lines, and ancillary files. It lists blocked files with source locations and binds the selected profiles and configuration to the original hashes. A blocked report returns exit status 1 and cannot be used to build an archive.

Use a stable input copy for long imports and comparisons. Adding files, including Finder metadata such as `.DS_Store`, changes the bound inventory. The workflow reports that change instead of silently changing the source snapshot; ordinary browsing of the separate archive does not require the original source directory.

Choose the timestamp setting explicitly:

- `unresolved` is the default. Native decimal time is retained, and normalized event time remains null.
- `labview-system` converts exact decimal seconds from the LabVIEW 1904 epoch into integer Unix nanoseconds. It preserves the computer clock's recorded timeline; it does **not** synchronize that clock to GPS.
- `labview-utc` remains an alias for the same zero-offset epoch conversion. It does not certify clock accuracy.

Native timestamp text and original record bytes remain available in either mode. The generated configuration identifies the computer clock as unverified and records that no GPS correction has been applied. GPS time-of-day that stays fixed while computer time advances is reported as a reference diagnostic, not used to adjust timestamps.

Known camera, application, and chart logs are retained as whole files. Unknown publisher CSVs remain blocked until their layout is reviewed. To intentionally preserve a particular unresolved file without interpreting it as telemetry:

```sh
tas publishers preflight /data/SKQJ22/publishers \
  --retain-only 'Other Logger/events.csv' \
  --output /work/SKQJ22-preflight.json
```

The path is relative to the selected source root. This explicit disposition does not create measurements from the file. Symlinks and non-portable source paths are rejected.

## Build and verify

Use a new output directory:

```sh
tas publishers build /data/SKQJ22/publishers \
  --preflight /work/SKQJ22-preflight.json \
  --output /work/SKQJ22-assessment \
  --batch-size 1000
tas publishers status /work/SKQJ22-assessment
```

The build rechecks the saved source/profile/configuration binding. If `--preflight` is omitted, it performs preflight itself; specify `--time-reference labview-system` on that build when system-time normalization is intended.

The output contains an ordinary TAS archive under `archive/`, the preflight report and frozen configuration, an import journal and its immutable input binding, build state, and reconciliation evidence. New publisher archives use v0.2 compact SQLite. Existing v0.1 archives and fixtures remain readable.

The lifecycle is preflight → importing → sealing → validating → reconciling → complete. A build becomes complete only after structural validation and full source reconciliation pass. Structural validity, preservation completeness, and scientific readiness are separate results. Rejected checksum records remain preserved with diagnostics; undocumented units and calibration remain unknown.

Open the resulting archive normally:

```sh
tas inspect /work/SKQJ22-assessment/archive
tas channels /work/SKQJ22-assessment/archive
tas serve /work/SKQJ22-assessment/archive
```

## Resume an interrupted build

Keep the original output and input files, then use the same source and output roots:

```sh
tas publishers build /data/SKQJ22/publishers \
  --output /work/SKQJ22-assessment --resume
```

The saved timestamp interpretation is reused unless explicitly supplied. Changed source hashes, membership, profiles, configuration, or framing cause a refusal to resume. Start a separate output when intentionally changing those inputs.

Resume verifies the durable source-record prefix rather than trusting a progress counter. A process may stop after a segment commits but before its journal updates; those committed acquisitions are recovered without duplication. Pending uncommitted records are replayed. Completed sealed segments retain their original bytes. Do not delete the journal or its `.inputs.json` companion to force an incompatible retry.

Imports use bounded batches, normally 1,000 acquisitions per commit. Progress distinguishes committed records from provisional work. The batch size can change on resume without changing scientific values or source order. There is one local writer and no transaction spanning every segment and the filesystem.

## Reconcile and export

Repeat the full source comparison when required:

```sh
tas publishers reconcile /data/SKQJ22/publishers /work/SKQJ22-assessment
```

Reconciliation compares original payload bytes and order, native and normalized timestamps, typed channel values, QC, source identity/hash/ordinal, configuration/profile bindings, and coverage. It also verifies whole-file originals, including ancillary logs. Its comparisons bind observations to their acquisitions, so equal timestamps cannot conceal swapped values.

For a separate Parquet snapshot:

```sh
tas compact /work/SKQJ22-assessment/archive \
  --output /work/SKQJ22-parquet --physical-line-ordinals
tas publishers reconcile /data/SKQJ22/publishers /work/SKQJ22-assessment \
  --archive /work/SKQJ22-parquet
```

The original compact SQLite archive remains intact. `--physical-line-ordinals` declares the publisher profile's physical start-line provenance. Original files are retained once, and native record slices are verified before duplicate payload storage is removed. The separate archive can be moved and opened without the original acquisition path.

## Schema variants

Publisher headings can be incorrect or inherited across software changes. The early SKQS22 inclinometer export has ten data fields under a nine-column heading. Its separate provisional stream retains positions 2–10 as exact text, with unknown meanings and no invented checksum layout. It does not shift those fields into the established nine-field stream. Literal empty strings and `NA` remain source text in that provisional profile.

Other recognized variants have separate profile and stream identities too. Inspect the selected profile and semantic status in preflight. A successfully preserved positional field is not an approved scientific measurement.

Keep original file names and relative paths. Where two reviewed headings have the same width, headerless rollover files inherit the nearest preceding reviewed heading in lexical file order. Missing or conflicting context blocks interpretation; matching column counts alone are insufficient.

Early Fluorometer 2 files reuse a different fluorometer's heading, even when their reported wavelengths change. Their six payload fields therefore use a separate provisional text profile instead of being labeled as established scattering quantities. Decimal-valued Flowmeter exports use a separate floating-point profile; the integer export profile remains unchanged. Original decimal text is preserved in both cases, and undocumented units or calibration remain unknown.

## Explorer

Start [TAS Explorer](../explorer/README.md), using an import root containing your cruise folders. At **Ingestion**, open **Import publisher logs**, select a publisher directory and clock interpretation, and run **Preflight publisher directory**. Review the complete counts and blockers before choosing a new archive name and building.

The background job uses the same import and reconciliation services as the CLI. It registers the archive only after preservation checks succeed and shows source reconciliation separately from archive integrity. Ordinary configured-file imports also use bounded batches and report parsed/rejected/invalid-field counts.

Publisher GUI builds do not yet offer an in-page resume button. Their assessment output is under the configured archive root and selected name; use `tas publishers build SOURCE --output ASSESSMENT --resume` to recover it. You can then register its `archive/` subdirectory in Explorer. Full GPS correction and AVI frame-time matching remain separate analysis steps.
