# Manual quality review in TAS Explorer

Manual period flags record scientific review decisions without rewriting acquisitions, timestamps, configuration revisions, or original QC. Flags travel with the archive and apply in the Python retrieval backend, including queries that use the archive's original policies.

## Mark a period

1. Open the archive's signal explorer and choose **Flag period**. Drag across one plot. Normal drag-to-zoom remains available in **Drag to zoom** mode. **Manage period flags** also supports direct timestamp entry.
2. Check the start and exclusive end. Times use the archive's system clock in UTC notation; this tool performs no GPS correction. Typed ISO timestamps require an explicit offset, preserve all nine fractional digits, and can alternatively be entered as decimal nanoseconds.
3. Select affected channels. The selection starts with the source plot; searchable instrument groups, displayed channels, and all-channel selection support additional targets. Channels need not be plotted. Target selection does not change the displayed plots.
4. Choose **Suspect (3)** or **Fail (4)**, give the scientific reason, optionally identify the reviewer, and review the exact interval and target list before saving.

Saved intervals are shaded on affected plots. The bands belong to the review revision used to retrieve each plot. The inspector separates manual decisions and inherited source evidence from original QC and output tests. Plot selection is a visual aid: inspect or type the final boundaries when precise timing matters.

The tool refreshes the last executed query after saving. It preserves that query's time range and analysis profile. If no query has run, use **Run query**. Editing general names, units, temporal filters, interpolation, and output tests stays on the dedicated **Archive settings** page.

## Scientific behavior

Intervals are start-inclusive and end-exclusive, `[start, end)`. Overlapping annotations combine conservatively: missing (9), fail (4), suspect (3), not evaluated (2), then pass (1). A manual decision cannot turn an existing failure into a pass. Untimed records cannot match an interval.

Manual source QC is applied before input eligibility and smoothing. Default eligibility accepts flags 1 and 2, so suspect or failed acquisitions do not contribute. Rejected intervals also interrupt smoothing, low-pass runs, interpolation, and previous-value holds across a fault, even when there are no acquisitions inside the interval. Nearest sampling can still select a clean observation on the same clean side of a boundary. A profile that explicitly admits suspect or failed inputs retains that quality and its provenance.

Manual QC is also applied at the requested output time after output tests. This preserves a fouling decision on a regular grid, even when no acquisition occurs at that grid time. An unavailable result can retain aggregate QC 9 alongside explicit `manual_qc: 4`. Native values remain available for inspection.

Review periods may extend beyond known coverage: this is useful for gaps and interpolation barriers. The form warns using available coverage information and does not clip the interval silently.

## Revisions, exports, and portability

Each save, revision, retraction, or reactivation creates an immutable audited snapshot under `analysis/manual-flags/` and atomically updates its head. The audit records before/after definitions, the reason, the supplied reviewer, and the server's UTC action time. Reviewer names are self-reported, not authenticated identities. Retract a mistaken decision with a reason; its prior history remains inspectable. Revising a retracted period reactivates it as another audited event.

Concurrent edits require the current revision. A conflict preserves the form draft and asks the operator to reload and review it. A read-only archive can be inspected; copy it to writable storage to save review decisions. Active imports hold the writer lock and must finish first.

Plots, observation cursors, and prepared exports bind a single manual-review revision. A changed revision invalidates cached retrieval results and stale cursors; exact availability counts remain independently cached. Prepared CSV exports include manual review and original-QC evidence after any review history exists. Their JSON manifest includes the complete captured review snapshot, processing profile, engine versions, query, and CSV checksum. Keep the manifest with the CSV. Copying or compacting an archive retains its analysis directory and audit history.

## Backend API

Direct API routes use `/explorer/archives/{id}`; Explorer's local proxy uses `/api/tas/archives/{id}`.

- `GET /manual-flags`: current `{revision, flags}` including retracted records.
- `POST /manual-flags`: create with `{start, end, channels, flag, reason, reviewer?, expected_revision}`.
- `PATCH /manual-flags/{flag_id}`: revise with the same complete definition and current expected revision.
- `POST /manual-flags/{flag_id}/retract`: `{expected_revision, reason, reviewer?}`.
- `GET /manual-flags/{flag_id}/history`: chronological audit events.

Query, observation-page, and export POST requests accept `manual_flags_revision` to require the current review revision; a stale revision returns HTTP 409. Plot results include the revision and relevant active interval definitions per series. This HTTP field is a concurrency guard, not a request to silently replay historical reviews.

Python callers can explicitly replay a historical snapshot without changing the archive head:

```python
from icyseas_telemetry import Archive, storage
from icyseas_telemetry.manual_flags import load_manual_flags

archive = Archive.open('/path/to/archive')
snapshot = load_manual_flags(archive.root, revision='...64-character revision...')
with storage.ObservationReader(archive.root, manual_flags=snapshot) as reader:
    rows = archive.observations('ctd.01.temperature', reader=reader)
```

Use one reader for a related set of operations so connections, metadata, and the review snapshot remain shared. Raw `archive.records()` and source-record previews remain acquisition evidence.
