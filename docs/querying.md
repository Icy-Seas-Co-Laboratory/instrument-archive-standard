# Querying an archive

Python, the CLI, and HTTP share one bounded read service. No external database is required. Observation queries return actual recorded samples, reconstructing inexpensive calibrated values when the frozen revision permits; `at` and `series` evaluate channel interpolation policies. Returned dictionaries carry source segment, record, configuration, and calibration references. Legacy SQLite, compact live SQLite, and sealed Parquet share this interface. Parquet access requires the optional `parquet` dependency; it does not require an external database.

```python
from icyseas_telemetry import Archive
archive = Archive.open('/tmp/tas-demo')

records = archive.records(stream='acs.01.binary', limit=10)
assert isinstance(records[0]['native_payload'], bytes)
observations = archive.observations(
    'ctd.01.temperature', start='2026-01-02T00:00:00Z',
    end='2026-01-02T00:00:01Z', limit=1000, offset=0,
)
for row in observations:
    print(row['native_value'], row['native_units'], row['value'], row['units'], row['qc'])
    print(row['physical'], row['calibration_id'], row['calibration_revision'], row['qc_results'])
print(archive.latest('ctd.01.temperature', as_of='2026-01-02T00:00:04Z'))
print(archive.at('2026-01-02T00:00:00.125Z',
                 channels=['ctd.01.temperature', 'flight.01.heading']))
print(archive.series('2026-01-02T00:00:00Z', '2026-01-02T00:00:05Z',
                     step_seconds=1, channels=['ctd.01.temperature']))
```

`records` and `observations` accept `time_basis='receive'` explicitly; the default is `event`. All filters use `[start,end)`. Missing timestamps are included when no corresponding time bound is supplied. Time-indexed interpolation uses event time. Canonical integer timestamps are signed 64-bit UTC Unix nanoseconds. ISO text must have an offset and at most nine fractional digits; nanoseconds are not passed through floating-point epoch conversion.

Duplicate event times never overwrite records. Evaluations select the most recently acquired sample at an exact duplicate timestamp. Out-of-order records remain indexed by their actual event time. Per-record and sample integer IDs are local to their segment; use the segment UUID together with the record/sample ID for identity.

Instrument and channel discovery includes retired identities with `active=false`; their records and observations remain queryable through revision metadata.

Range queries default to 1000 results and allow at most 10,000 per request. Use `limit`/`offset` and bounded time windows; offsets are capped at 10,000, so use successive time windows for larger exports. `series` permits at most 10,000 total evaluated values across all channels. Its grid is `start + k*step` for nonnegative integer `k`, excluding `end`; step sizes must represent a positive whole number of nanoseconds.

## Interpreting evaluated values

Each result includes `value`, `units`, requested `timestamp_ns`, `source_timestamps_ns`, `source_records`, `method`, `status`, aggregate `qc`, `data_gap`, `usable`, `reason`, and optional `age_seconds`. Consult `usable` and `reason` before analysis. Missing or rejected inputs never become invented zero measurements.

Compact QC is calculated from the value and immutable channel definition using missing/gross-range checks; it is not stored once per observation. `qc_results` still exposes individual flags/reasons. Stored legacy QC remains readable. Unknown scientific QC is explicitly flag 2; missing values have flag 9. Rate-of-change/flatline processing is outside new compact scope.

Exact timestamp values preserve the actual value and applicable QC, including failures, with `usable=false` under a rejecting policy. `latest` chooses the latest actual observation at or before `as_of`; it never searches backward for an older passing value. An observation older than `max_age_seconds` is `stale`. If no maximum age is configured, no automatic age cutoff is imposed. Historical `latest` queries should supply `as_of` to avoid comparing an old deployment to today's date.

Linear methods require both immediate surrounding observations and cannot extrapolate or cross a configuration revision. A rejected or missing immediate neighbor blocks interpolation; it is not removed before finding a more distant accepted observation. Nearest selection similarly does not substitute a farther good observation for a closer rejected one, and refuses mismatched bracketing configuration revisions. Previous selection uses the actual preceding sample and its revision policy. Mathematical definitions and tie rules are in [the specification](../SPECIFICATION.md).

`data_gap=true` identifies unavailable coverage or an exceeded configured gap/distance/age limit. A gap returns its reason and missing/gap semantics, without inserting a sample. An exact-only request between existing observations can have `reason="no_exact_observation"` without proving an acquisition gap. No gap threshold is inferred from a nominal rate. A stale `latest` result retains the actual stored value and sample QC while marking it unusable; flag 9 gap results describe absent evaluated values. Consult `usable`, `reason`, and `data_gap` together; absent and scientifically invalid observations are different states.

Python `records` returns exact native bytes whether physically inline or resolved from an archive-local source byte range. Source-reference mode preserves complete retained originals; inline record-only mode makes no promise about skipped source-file headers or ancillary files. Source provenance and immutable revisions identify the interpretation used.

## CLI

```sh
tas inspect /tmp/tas-demo
tas channels /tmp/tas-demo
tas query /tmp/tas-demo --channel ctd.01.temperature \
  --start 2026-01-02T00:00:00Z --end 2026-01-02T00:01:00Z
tas validate /tmp/tas-demo
tas rebuild-index /tmp/tas-demo
```

Use `tas query --help` for instant, latest, series, record, and pagination options. Validation checks source configuration snapshots, identities, SQLite/Parquet structures, frozen compact definitions, provenance references, source manifests/byte ranges, typed channel semantics, and checksums. Compact flags are derived consistently from that frozen definition. Rebuilding the catalog does not reprocess observations or change sealed segments.

## HTTP

```sh
tas serve /tmp/tas-demo --host 127.0.0.1 --port 8000
curl 'http://127.0.0.1:8000/v1/archive'
curl 'http://127.0.0.1:8000/v1/channels'
curl 'http://127.0.0.1:8000/v1/channels/ctd.01.temperature/latest?as_of=2026-01-02T00:00:04Z'
curl 'http://127.0.0.1:8000/v1/records?stream=acs.01.binary&limit=1'
curl 'http://127.0.0.1:8000/v1/observations?channel=ctd.01.temperature&limit=10'
curl 'http://127.0.0.1:8000/v1/at?timestamp=2026-01-02T00:00:00.125Z&channels=ctd.01.temperature&channels=flight.01.heading'
curl 'http://127.0.0.1:8000/v1/series?start=2026-01-02T00:00:00Z&end=2026-01-02T00:00:05Z&step_seconds=1&channels=ctd.01.temperature'
```

Repeat `channels=` to select multiple channels. Channel discovery includes retired definitions marked `active=false`. Omitted channel lists select all discovered channels, including retired channels; pass an explicit list to select only active scientific products. Offset plus signs in URLs must be escaped as `%2B`; `Z` avoids that issue. Unknown channels return HTTP 404; invalid ranges, timestamp forms, and bounds return 422. Generated request and response schemas are at `/docs` and `/openapi.json`.

HTTP `native_payload` is always a standard Base64 string, for both text and binary records, accompanied by `native_payload_encoding = "base64"`. Decode it with `base64.b64decode(...)`; `payload_encoding` describes the original content encoding. Python returns the original `bytes` directly. JSON numeric timestamps can exceed JavaScript's exact integer range; JavaScript clients must use a lossless JSON integer parser for nanosecond precision.

The `/v1` URL identifies the public transport contract; v0.2 identifies storage/configuration behavior. Migrating physical segments does not require clients to choose a format-specific endpoint.
