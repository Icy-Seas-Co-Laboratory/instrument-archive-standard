# Reusable retrieval processing

IAS Explorer prepares reusable analysis outputs through the Python retrieval backend. The frontend edits and submits settings, then displays backend results. It does not smooth, interpolate, aggregate, convert scientific values, or calculate scientific quality flags.

Profiles can also define [versioned scientific transformations](scientific-transformations.md) before and after smoothing. For a profile without a transformation recipe, the pipeline is:

1. Read archived observations with their historical calibration, timestamps, identities, and source quality.
2. Select eligible source flags and apply an explicitly configured unit conversion.
3. Apply temporal filtering or smoothing at source observation times.
4. Evaluate requested times by interpolation/sample selection, or explicitly aggregate a time window.
5. Flag processed outputs and retain source quality separately.
6. Return observations, plots, or full-resolution CSV with processing provenance.

Profiles preserve the acquisition configuration and original data. Their JSON definitions and immutable revisions travel alongside the archive under `analysis/profiles/`. A portable snapshot created by `Archive.compact()` includes these profiles.

## Use Explorer

Choose **Archive settings** from a catalog card, or **Manage archive settings** in Explorer, to open `/archives/<id>/settings`. The page loads quick metadata and profiles without scientific queries. Its source → channel hierarchy supports shared temporal editing at source level and individual units/output flagging at channel level. Source edits materialize per-channel temporal policies in the draft; they preserve channel-specific names, units, conversions, and flagging. Non-numeric/array channels are explicitly excluded from the numeric source editor and retain individual policies.

**Save and use in Explorer** persists an immutable archive revision and returns with that saved profile selected. **Preview without saving** returns with a local snapshot. Extra save-only/portable actions are under **More profile actions**. Local drafts survive navigation; revision checks prevent overwriting concurrent saves. Query mode, selected plots, and time range are retained in Explorer. Review them and select **Run query** explicitly. Aggregation profiles require Regular series mode, chosen in Explorer.

Opening an archive uses `metadata?detail=overview`, which reads published catalog bounds and reports unknown exact channel counts as null. Estimated channel bounds are labelled. **Load detailed coverage** explicitly computes exact counts, and **Full coverage** / **Common range** fetch exact bounds before setting the requested range. These actions do not start scientific queries. Missing catalog bounds prevent an automatic unbounded query; users must choose a range or request detailed coverage. A restored profile or saved range always requires an explicit Run query, including after a page reload.

Names are display labels; stable channel keys and source identities remain intact. A unit label correction uses scale 1 and offset 0. A numeric conversion requires explicit output units, scale, and offset. Values already reflect the original archive's applicable calibration before this optional conversion.

Use **Copy settings to specific channels…** to open a modal with independently selected targets and categories: temporal settings (default), output flagging, and units/conversion. Review the complete target list before copying. Names and source identities remain unchanged. Thresholds and conversions require scientifically compatible targets. Backend validation rejects methods incompatible with a channel's value type.

**Use original archive policies** restores ordinary retrieval. Portable JSON can be imported as a draft, then validated against the receiving archive. The desktop application displays copyable profile JSON and provides native Save As for CSV and its processing manifest.

## Temporal methods

**Mean and median smoothing** use durations in seconds, with centered or trailing windows and an explicit minimum number of eligible samples. The mean weights eligible observations equally rather than integrating over elapsed time. Smoothing occurs at source timestamps before resampling. These windows include their endpoints. Centered windows read future context; trailing windows are causal. Rejected values, revision boundaries, and configured gaps delimit filter runs.

**Exponential low-pass** is a causal, time-aware first-order filter. For adjacent eligible observations separated by `dt`, its update coefficient is `1 - exp(-dt / time_constant)`. The time constant, gap reset threshold, and warm-up behavior are explicit. It handles irregular observation spacing without pretending the source is uniformly sampled. It is not a configurable Butterworth filter.

An IIR low-pass depends on its preceding contiguous run. The backend reads that history rather than restarting at the visible plot edge. Initial queries may therefore scan substantial source history. Warm-up, reset, and contributing-source diagnostics remain part of the result; cancellation and source-read progress stay available.

**Exact observations only** returns a value only at an actual acquisition timestamp. A regular grid anchored to another channel's fractional timestamp may consequently contain entirely unavailable values.

**Nearest observation** requires a maximum distance. **Previous observation** requires a maximum age. **Linear interpolation** requires a maximum bracket gap; circular interpolation additionally requires an explicit period. These settings do not permit crossing a configuration revision or filter-run boundary silently.

**Aggregation** is an alternative to interpolation in Regular series mode. Mean, median, minimum, and maximum operate on the eligible, optionally smoothed source observations inside a window at each target time. Aggregation is sample-weighted, not weighted by elapsed time. Its window is half-open `[start, end)`, so adjacent nonoverlapping windows do not double-count their shared boundary. Window alignment, duration, and minimum sample count are explicit. Overlapping windows intentionally reuse observations.

Filtering and aggregation windows are bounded to 100,000 source observations; overly broad windows produce an actionable error. Window context can extend outside the requested output range. No stage applies a GPS correction or changes acquisition timestamps.

## Quality and provenance

Source eligibility precedes smoothing so rejected measurements do not silently contaminate neighboring values. Missing values cannot be eligible inputs. Processed outputs can have range, absolute rate-of-change, and flatline tests. Temporal output tests use backend history rather than browser state. Insufficient history is not reported as a scientific pass.

Returned rows distinguish `source_qc` and `source_qc_results` from `output_qc` and `output_qc_results`. The aggregate `qc` conservatively retains relevant source and output quality. Processing context identifies source counts/spans, exclusions, window or run information, and warm-up/reset decisions. Window/IIR provenance uses compact bounds and diagnostics; endpoint references are explicitly identified as endpoints rather than an exhaustive contributor list.

Observation pages and CSV preserve native acquisition identity, including duplicate-time and untimed records. Point evaluation resolves duplicate timestamps using IAS's authoritative acquisition ordering. Untimed observations cannot undergo temporal evaluation; exports retain their original native value and identify the processed value as unavailable.

The processing manifest accompanies a prepared CSV export. It contains the complete profile and digest, engine version, resolved query, source configuration revisions, archive fingerprint, row count, columns, and CSV SHA-256. Keep the JSON manifest with the CSV. The CSV itself carries the profile digest and per-row processing/quality diagnostics without repeating the entire profile on every row.

## Backend interfaces

Explorer query, observation-page, and export POST bodies accept an optional `analysis` object:

```json
{
  "channels": ["ctd_1_publisher.Temperature"],
  "mode": "series",
  "start": "2022-07-12T12:00:00Z",
  "end": "2022-07-12T14:00:00Z",
  "step_seconds": 3600,
  "analysis": {
    "schema_version": 1,
    "name": "Hourly nearest CTD",
    "channels": {
      "ctd_1_publisher.Temperature": {
        "interpolation": {"method": "nearest", "max_distance_seconds": 30}
      }
    }
  }
}
```

Direct routes begin with `/explorer/archives/{archive_id}`; the local desktop/browser server exposes them under `/api/ias/archives/{archive_id}`. Query results include the canonical profile digest and engine version. Profile list/save endpoints are `/analysis-profiles`; an immutable revision is readable at `/analysis-profiles/{profile_id}/revisions/{digest}`. Updating a profile requires its identifier and `expected_revision` to avoid overwriting a concurrent edit.

Python callers can use the same backend engine:

```python
from icyseas_ias import Archive
from icyseas_ias.analysis import AnalysisProfile, iter_analysis

archive = Archive.open("/path/to/archive")
profile = AnalysisProfile.model_validate(profile_definition)
rows = iter_analysis(
    archive, "ctd_1_publisher.Temperature", profile=profile,
    mode="series", start="2022-07-12T12:00:00Z",
    end="2022-07-12T14:00:00Z", step_seconds=3600,
)
```

`archive.iter_processed(profile, channels=[...], mode="series", start=..., end=..., step_seconds=...)` provides the same pipeline across several channels with a shared read context. It yields full-resolution processed rows without requiring Explorer or a browser.

Sparse grids seek indexed source neighbors and reuse operation-local connections and metadata. Dense grids retain bounded streaming. Plot simplification happens after scientific processing; it does not change the full-resolution observations or CSV. Cache identities include the profile digest, engine version, scientific archive fingerprint, and applicable query bounds. Changing a profile cannot reuse a different profile's results.

Maintainers must change `ENGINE_VERSION` when numerical or eligibility semantics change. Its value participates in profile digests and cache identities; it is a reproducibility contract, not merely a user-interface version.


## Manual interval review

[Manual quality review](manual-quality-review.md) adds archive-wide suspect/fail intervals independently of analysis profiles. The backend applies source annotations before eligibility and filtering, respects rejected interval barriers, and applies requested-time annotations after output tests. Original source QC, contributor review evidence, and output tests remain separate. Every related read uses one captured review revision; cache and observation-cursor identities include it. Prepared export manifests preserve the full snapshot with the profile and CSV checksum. Source acquisitions and their immutable configuration revisions remain unchanged.

Saved schema-1 profiles from `tas-analysis-1` remain readable after upgrading to `tas-analysis-2`. Their immutable definitions and recorded digests are verified against the engine identity that saved them. Retrieval uses the current engine and reports its current digest/version; saving the definition again creates a current-engine revision while retaining the prior revision. This preserves definitions and auditability, rather than claiming numerical replay by an engine that is no longer running. Unknown future engine identities are rejected.
