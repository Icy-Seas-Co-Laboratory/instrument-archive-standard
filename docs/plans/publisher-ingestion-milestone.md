# Dependable publisher ingestion milestone

Status: implemented; source-preservation acceptance passed 2026-12-03. See the [acceptance results and evidence](../reviews/2026-12-03/milestone-acceptance/RESULTS.md). This plan was prepared from the [publisher timing review](../reviews/2026-12-03/REVIEW.md).

## Outcome

A user can select a publisher directory, inspect a complete preflight report, build a compact TAS archive, recover an interrupted import, and obtain separate integrity and source-reconciliation results. Every source file and telemetry row is accounted for. Original bytes and exact native timestamps remain traceable.

The acceptance datasets are the supplied SKQJ22 and SKQS22 publisher collections. The current baseline is 1,441 recognized telemetry files containing 9,641,365 numeric rows, plus 504 other publisher-area CSV files inventoried separately. The early SKQS22 inclinometer variant accounts for 37,198 ten-field rows in 22 files. These counts are comparison points for the current source snapshot, not hard-coded library assumptions.

## Boundaries

- Preserve computer/system time as the coordinate for later telemetry and AVI matching. Exact LabVIEW epoch conversion must remain separate from GPS synchronization.
- Preserve raw source text and bytes. A zero representation offset must not imply that the computer was synchronized to GPS. Unresolved representation settings continue to produce null normalized event time with native time retained.
- Deliver source inventory, publisher profiles, preflight, compact import, basic CLI restart/resume, and full reconciliation in this milestone.
- Defer fitted GPS clock models, correction of timestamps, AVI ingestion changes, a combined deployment format, and the one-command GUI launcher. Minimal Explorer integration should reuse the new preflight and import service; broader GUI recovery controls belong to the next milestone.
- Keep existing archives and immutable configuration revisions readable. Write new acceptance archives to separate destinations and leave originals intact.

## Implementation sequence

### 1. Define the import contract and regression fixtures

Capture small representative fixtures for normal headers, blank rollover prefixes, header-only files, checksum disagreements, malformed rows, the ten-field inclinometer variant, and ancillary camera/application logs. Preserve line endings and original timestamp spelling. Use minimal fixtures whose provenance and redistribution suitability are documented; keep full cruise data external to the repository.

Define versioned preflight and result structures. Distinguish source-file identity, schema/profile identity, clock interpretation, import state, and scientific evaluation status. Bind an import to source relative paths and content hashes, frozen configuration/profile revisions, and framing options.

Pin the intended timestamp contract in tests: original decimal text, exact integer epoch conversion, shared system-clock identity where supported by evidence, no GPS offset applied, and explicit unknown synchronization status. Cover nanosecond boundaries, duplicate/out-of-order times, midnight, unresolved time, and malformed numeric tokens. Decimal precision is a representation property, not a claim of clock accuracy.

**Acceptance:** regression fixtures reproduce the known failures and define the expected retained records, parsed timestamps, diagnostics, and observation eligibility before implementation changes.

### 2. Add publisher profiles and complete preflight

Separate discovery/classification from conversion. Inventory every file under the selected publisher root, including an explicit disposition for hidden or unsupported files. Classify files as supported telemetry, an explicitly recognized schema variant, retained ancillary material, or unresolved input. Preserve ancillary logs as whole files without forcing them through a telemetry CSV parser.

Introduce versioned publisher profiles with declared framing, expected header evidence, field layout, native timestamp representation, and interpretation metadata. Select a profile using explicit evidence; publisher name or column count alone must not establish scientific meaning. Full preflight must check every telemetry row with bounded memory, rather than promoting a sampled wizard suggestion to an authoritative schema.

For the ten-field inclinometer layout, first inspect all variant files and compare available header/configuration evidence. Preserve the ten source fields without shifting them into the nine-field mapping. If meanings remain unresolved, use a clearly separate provisional stream/profile with positional text fields, unknown units, no invented calibration, and explicit semantic status. Index the first field as time only under a declared profile that establishes that position. Keep the established nine-field profile unchanged. Do not silently combine incompatible channel definitions or assert a checksum layout that has not been established.

Produce machine-readable and concise human-readable reports containing:

- Source paths, sizes, hashes, classifications, profile selections, and retention dispositions.
- File/row totals, headers/blanks, schema mismatches, parser failures, invalid fields, integrity failures, and missing values as distinct counts.
- Native and normalized time coverage, untimed records, clock interpretation, and ordering anomalies.
- Blocking issues with file/line examples, plus separately identified unknown scientific metadata.

Record frozen GPS time as a timing-reference diagnostic; it need not block preservation of those rows. State that no GPS correction has been applied. This milestone does not approve a general stale-reference threshold or construct a correction model.

Allow inventory/report creation even when import is blocked. Unknown telemetry layouts must remain visibly unresolved; supported retention-only treatment must be explicit. A changed source or configuration invalidates its preflight binding.

**Acceptance:** both publisher roots can be inventoried without an unmapped-directory crash. All 37,198 known variant rows are identified; ancillary files receive explicit retention dispositions. Unsupported shapes block their scientific interpretation before archive construction.

### 3. Make new compact imports fully reconcilable

Make the new publisher workflow generate an explicit v0.2 configuration and choose compact storage. Preserve deliberate v0.1 fixtures and legacy reads; do not rewrite old configurations to change their storage behavior.

Refactor DPI reconciliation to use logical record/sample iterators across legacy SQLite, compact SQLite, and sealed Parquet. The current reconciler directly queries legacy `samples` tables and stored QC, so changing only the import default would leave a verification gap.

Compare the archive with an independent source interpretation using streamed, length-delimited comparisons. Bind each value to its source record and channel, including when timestamps repeat. Check raw payloads and order, native timestamp text, normalized time, typed values, applicable QC, configuration/profile identity, source path/hash/ordinal, and coverage. Verify whole-file retention separately from observation-record retention. Structural validation and complete reconciliation must remain separate results.

Account for every source row using disjoint categories such as framing, parsed acquisition, and retained rejected record. Count missing or invalid individual fields separately because those counts can overlap a parsed acquisition. Never force record totals and channel-observation totals to match.

**Acceptance:** the same supported fixture inputs reconcile across all three storage representations. Intentional payload/value association corruption is detected even when timestamps and aggregate counts agree. Existing legacy compatibility tests continue to pass.

### 4. Share bounded batching and durable recovery

Move file-import orchestration into a shared service used by the publisher command, ordinary CLI file ingestion where applicable, and Explorer. Reuse the existing parser and writer rather than maintaining a second scientific pipeline.

Use configurable bounded record batches, initially retaining the established 1,000-record default. Avoid both per-record commits and whole-file transaction scopes. Preserve logical CSV framing and physical source locations; resume offsets must never split a multiline record. Keep memory bounded independently of source size.

Persist an import identity and per-file progress journal. Report committed and provisional progress separately. Resume only when source hashes, selected profiles, immutable configuration, and framing options still match. Preserve distinct original paths even when files have identical bytes or basenames.

The journal must not claim durability beyond the actual SQLite records. Reconcile it against durable source ordinals/positions after restart, including rotation commits that happened before a journal update. Resume from a verified committed prefix, reject incompatible output, and prevent duplicate or skipped acquisitions. There is no filesystem-wide transaction across all streams, segments, and the catalog.

Use explicit states such as preflight, importing, interrupted, sealing, validating, reconciling, complete, and failed. A destination is complete only after the required verification stages pass. Keep failed/interrupted output recoverable and unregistered as complete. This milestone supplies CLI recovery and shared backend behavior; the full GUI recovery experience is deferred.

**Acceptance:** termination and restart at batch commit, segment rotation, progress publication, and sealing boundaries yield the same ordered logical acquisitions as an uninterrupted import, without missing or duplicated rows. Source/configuration changes cause a clear refusal to resume. Existing sealed segments are not rewritten by recovery.

### 5. Expose the workflow and results clearly

Provide discoverable CLI entry points for preflight, build/resume, status, and reconciliation, with JSON output and meaningful failure exit codes. Final command names should follow the existing `tas` CLI conventions rather than introduce another standalone interface.

Update the ingestion documentation and examples to use the supported compact publisher workflow. Include a small runnable example and a documented recovery procedure. Distinguish archive integrity, source completeness, parser acceptance, and scientific readiness in all summaries. A retained invalid record must not disappear from accounting or be presented as a scientifically validated observation.

Adapt Explorer's existing import path to the shared service and surface preflight blockers and final counts. Preserve current file/configuration workflows and avoid expanding this milestone into a GUI redesign.

**Acceptance:** a user can follow the documented command sequence, identify blocked source files, recover an interrupted build, and distinguish a complete preserved archive from a scientifically approved dataset.

## Work packages and dependencies

| Package | Main areas | Depends on |
| --- | --- | --- |
| Contract, fixtures, and publisher preflight | `dpi_profile.py`, `dpi_registry.py`, new focused profile/preflight module, parser tests | Existing review evidence |
| Format-independent reconciliation and compact default | `dpi_convert.py`, logical storage readers, conversion/format tests | Frozen profile and result contract |
| Shared batching and recovery | `ingestion.py`, a focused import orchestration module, recovery tests | Import identity and framing contract |
| CLI and minimal Explorer integration | `cli.py`, `explorer_management.py`, configuration/preflight boundary, docs | Shared import service and reconciliation |
| Full cruise acceptance | External source collections, new output directories, evidence reports | All preceding packages |

Prefer small reviewable changes in this order. Keep compatibility repairs and ingestion behavior testable before connecting UI controls. No physical archive format change should be introduced unless the implementation demonstrates that existing provenance and metadata cannot support the required invariant; document and version any such change explicitly.

## Full cruise acceptance

Run SKQJ22 and SKQS22 independently. For each collection:

1. Complete full preflight and record every file's classification, hash, and disposition.
2. Build a new compact archive, retain originals, seal, and run structural validation.
3. Reconcile every telemetry row and every emitted observation with the selected source profile, including exact timestamp text and integer normalization. Establish the variant's expected emitted fields from its reviewed profile rather than reusing the old nine-field sample total.
4. Verify retained ancillary files byte-for-byte. Recompute source hashes to establish that originals remain unchanged.
5. Export a separate Parquet snapshot and repeat logical preservation checks, including native source reconstruction.
6. Relocate a copy and verify normal reads and catalog rebuilding.
7. Exercise controlled interruption/resume on representative multi-file inputs and compare complete ordered results with an uninterrupted run. Keep this acceptance output separate from the primary reconciliation archives.
8. Record elapsed time, peak memory, output/source sizes, and query smoke checks. Compare with the current implementation under the same workload; report measurements without inventing throughput or storage guarantees.

For the current source snapshot, account for all 9,641,365 numeric telemetry rows and all 504 separately inventoried publisher-area files. Preserve expected rejected/integrity-failed records with explicit reasons; completeness does not require pretending every row is scientifically usable. No normalized timestamp may change merely because the storage representation changes. No GPS correction may be applied implicitly.

Run targeted tests during each work package, then the full Python suite and the Explorer checks affected by integration. Full-scale data stays outside version control; commit concise reconciliation, recovery, and performance evidence with source hashes.

## Definition of done

The milestone is complete when both publisher collections pass source accounting and full reconciliation in compact SQLite and Parquet, the schema variant is explicitly represented without guessed scientific meanings, interrupted builds can safely resume through the CLI, and the documented workflow exposes blockers and usable-data counts clearly. Originals and existing archives remain unchanged, and all timestamps retain their declared system-clock interpretation without GPS correction.
