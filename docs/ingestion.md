# Historical and live ingestion

Create a deployment from a validated configuration, then use one local writer. Every append parses the record, checks calibration applicability, and transactionally stores the original payload and typed native/scientific values. Compact storage uses one event row with channel columns; sample-local QC is evaluated at retrieval from the immutable configuration. File ingestion calls this same append method.

```python
from icyseas_telemetry import Archive

archive = Archive.create('/tmp/new-deployment', 'examples/isiis_dpi/instruments.toml',
                         storage_layout='compact')
with archive.writer() as writer:
    writer.ingest('ctd.01.csv', 'measurements.csv', retain_original=True)
    writer.append(
        'ctd.01.csv',
        b'2026-01-02T00:00:00.050000000Z,1001,32.1,10.0\n',
        receive_time_ns='2026-01-02T00:00:00.060000000Z',
        provenance={'source_name': 'local acquisition', 'sequence': 1},
    )
    writer.seal()
```

The example CSV header is `timestamp,temperature_count,salinity,pressure`. Explicit configuration field names are required, including for header-bearing files. `has_header` determines whether the first logical CSV row is consumed as a header. JSONL and NMEA have one record per line. Binary files are split at the configured record length; an incomplete final frame is retained with a diagnostic.

Malformed records and invalid NMEA fixes/checksums remain in `records`, with diagnostic information and an invalid parsing status. They do not produce apparently valid scientific samples. A valid record with a missing channel value produces a missing sample with QC 9. QC failures remain queryable.

## Source retention and external times

```sh
tas init /tmp/new-deployment --config examples/isiis_dpi/instruments.toml --storage-layout compact
tas ingest /tmp/new-deployment measurements.csv --stream ctd.01.csv --retain-original
tas seal /tmp/new-deployment
```

Source provenance includes the source name, SHA-256 digest, record ordinal, and relative retained path when retention is enabled. Originals are copied under `sources/<digest>-<basename>` to avoid name collisions. Payloads in records are retained regardless of source-file retention. CSV headers live in the original retained file and configuration rather than becoming observations.

For records without internal event times, supply external timestamps to `append`, or a sidecar during file ingestion:

```csv
ordinal,event_time
1,2026-01-02T00:00:00.000000001Z
2,2026-01-02T00:00:00.100000001Z
```

```python
with archive.writer() as writer:
    writer.ingest('acs.01.binary', 'frames.bin', sidecar='frame_times.csv', retain_original=True)
    writer.seal()
```

Ordinals are unique positive 1-based source record positions. For CSV, the header occupies ordinal 1. A sidecar time is explicit reconstructed event-time information; it never derives from nominal sample rate. Sidecar provenance is retained, and the original sidecar is copied when source retention is enabled. Missing sidecar entries do not invent timestamps.

Event time and reception time are independent. Reception time stays null unless supplied; the writer has a separate acquisition time for rotation. Supply `event_time_ns` when the record has no absolute native event time. A configured native timestamp takes precedence; remove its `timestamp_field` declaration when intentionally reconstructing time from an external source. For undated GGA, an explicit external absolute timestamp takes precedence over date inference. `source_timestamp` preserves native timestamp information. Live producers should supply reception time when available, and set `timestamp_basis` and uncertainty explicitly when supplying reconstructed timestamps.

## Live envelopes

`tas append /tmp/new-deployment` reads JSON envelopes, one per line, from stdin. Text payloads use `payload`; arbitrary bytes use standard Base64 in `payload_base64`.

```json
{"stream":"ctd.01.csv","payload":"2026-01-02T00:00:00Z,1000,32.0,10.0\n","receive_time_ns":"2026-01-02T00:00:00.010000000Z","provenance":{"source_name":"acquisition"}}
```

Envelope fields are the keyword arguments to `ArchiveWriter.append`: `event_time_ns`, `receive_time_ns`, `source_timestamp`, `source_sequence`, `timestamp_basis`, `timestamp_uncertainty_ns`, `provenance`, and optional `acquisition_time_ns`. Canonical integer times are nanoseconds; ISO strings require explicit UTC offsets. `append` does not consume CSV headers, so live payloads must contain data rows in configured column order.

## Rotation, recovery, and portability

The default rotation is one hour of acquisition time or 128 MiB including the WAL, checked before each append. Event times can arrive out of order without changing partitions. One frame can take a segment just beyond its size limit. Change limits through `archive.writer(segment_seconds=..., max_segment_bytes=...)`.

A writer context closes connections and releases the local process lock; it leaves segments active unless `seal()` is called. Committed records survive interrupted processes. On restart, acquisition counters and parser date context are reconstructed from committed records in acquisition order. Compact sample-local QC has no history to replay. Legacy segments retain their original stored temporal QC behavior. Pending uncommitted SQLite changes are not observations. An append failure closes the writer so in-memory parser/QC state cannot diverge from committed data; reopen a writer before retrying.

Sealing commits, checkpoints WAL, switches to a standalone database, checks integrity, closes the writer, writes a SHA-256 sidecar, and updates the catalog. Seal before copying or transporting a deployment. Live WAL readers must use a local filesystem; live network-filesystem access and distributed writing are outside scope.

After an interrupted finalization, `tas seal` completes missing checksum publication. A previously published catalog checksum must match before restoring a missing sidecar. Run `tas validate` afterward.

Configuration edits are detected before new appends. Invalid changes are rejected. A valid revision seals active segments and starts new ones under immutable configuration bytes; old products remain unchanged. For a new calibration applied to old native records, build a fresh archive. Storage compaction preserves the applicable immutable calibration and does not reinterpret it.

## Rebuild a fresh archive from native records

If originals were not retained, query preserved payloads and feed them through a new configuration. Replay acquisition order, not event-time order. This small example handles one stream; repeat it for each source stream and use bounded windows for very large deployments. Keep source and destination archives separate.

```python
from icyseas_telemetry import Archive

source = Archive.open('/tmp/original-deployment')
derived = Archive.create('/tmp/reprocessed-deployment', 'revised-instruments.toml')
stream = 'ctd.01.csv'
rows = []
offset = 0
while True:
    if offset > 10_000:
        raise ValueError('Use bounded source windows for larger streams')
    page = source.records(stream=stream, limit=1000, offset=offset)
    rows.extend(page)
    if len(page) < 1000:
        break
    offset += len(page)
# Range queries sort by event time; re-ingestion preserves acquisition order.
rows.sort(key=lambda row: row['acquisition_number'])
with derived.writer() as writer:
    for row in rows:
        writer.append(
            stream, row['native_payload'],
            event_time_ns=row['event_time_ns'],
            receive_time_ns=row['receive_time_ns'],
            source_timestamp=row['source_timestamp'],
            source_sequence=row['source_sequence'],
            timestamp_basis=row['timestamp_basis'],
            timestamp_uncertainty_ns=row['timestamp_uncertainty_ns'],
            provenance={
                'derived_from_segment': row['segment_uuid'],
                'derived_from_record': row['record_id'],
                'original_provenance': row['source_provenance'],
            },
        )
    writer.seal()
assert derived.validate()['valid']
```

This script retains the normalized event-time interpretation for reproducibility. To change timestamp interpretation intentionally, use a separate reviewed reconstruction procedure and document it in provenance. Original record numbers remain provenance; the derived archive assigns its own acquisition numbers and software/calibration revisions. The example buffers one stream; it is a clear starting point rather than a bulk export or unrestricted processing graph.

## Batching large local imports

`writer.ingest()` now commits bounded groups of 1,000 acquisition records by default; pass `batch_size=` to change that limit. An explicit surrounding `writer.batch()` retains caller-controlled transaction scope. For a complete publisher folder with preflight and resumable source accounting, use the [publisher workflow](publisher-ingestion.md).

Use an explicit batch to share a transaction across a bounded group of appends:

```python
with archive.writer() as writer:
    with writer.batch():
        for payload in bounded_chunk:
            writer.append('ctd.01.csv', payload)
    writer.seal()
```

Use repeated chunks (the DPI converter uses 1,000 logical records), rather than loading a whole deployment into memory. Readers see committed records. Batch entry fixes the configuration revision; the next batch or ordinary append detects edits. Rotation commits preceding segment data before sealing. An exception closes the writer and rolls back pending transactions; previously committed segments remain. There is no atomic transaction spanning every SQLite segment or instrument.

The real [DPI conversion protocol](../reference_deployments/SKQ202210S-Transect8/CONVERSION_PROTOCOL.md) also covers publisher-wide column definitions, blank rollover-file prefixes, exact LabVIEW timestamps, and full source reconciliation.

## Export compact sealed archives

Version 0.2 configurations default to compact live SQLite; version 0.1 defaults to legacy unless explicitly opted in. Both use the same writer API. Parquet requires `python -m pip install -e '.[parquet]'`.

```python
source = Archive.open('/tmp/new-deployment')
source.compact('/tmp/sealed-deployment', segment_format='parquet',
               retention='source-reference', source_root='/path/to/originals')
```

```sh
tas compact /tmp/new-deployment --output /tmp/sealed-deployment \
  --format parquet --retention source-reference --source-root /path/to/originals \
  --row-group-seconds 300 --compression-level 3
tas validate /tmp/sealed-deployment
tas rebuild-index /tmp/sealed-deployment
```

The output must be a new path separate from the input. The source archive remains intact. Export writes a `.pending` output, verifies every Parquet physical cell against its compact SQLite staging file, writes checksums, rebuilds the catalog, and publishes the new directory by atomic rename. Failed exports leave an explicitly unfinished output for inspection. Do not treat pending files as finalized archives.

Defaults are Zstandard level 3 and 300-second event-time row groups. Time buckets align to integer multiples of 300 seconds from the Unix epoch. Groups preserve acquisition order; a late event crossing a bucket boundary starts another group rather than moving a record. Empty buckets add no data. Unknown event times remain null and form separate groups of at most 4,096 rows. Time groups split at 65,536 rows to bound buffering at high rates.

Python accepts `row_group_seconds=300` on `Archive.compact()` and `columnar.seal_parquet()`. The existing `row_group_size=N` remains a fixed-count override; supplying both options is an error. CLI `--row-group-seconds` and `--row-group-size` are likewise mutually exclusive. The chosen policy is recorded in the Parquet footer and export metrics. Live segment defaults remain `segment_seconds=3600` and `max_segment_bytes=134217728`; these use acquisition time and size independently of archival grouping.

`source-reference` retains originals once and proves each native payload's byte slice before removing its duplicate inline copy. The source manifest records original relative path, retained path, bytes, and SHA-256. Supply `source_root` to include ancillary files and skipped headers/blanks in the whole-source preservation promise. Without that directory, only originals already retained by the input can be included. Unmapped native records stay inline.

`inline` preserves exact observation-record payloads and provenance while excluding a whole-file preservation promise for skipped headers, blank lines, or ancillary files. Existing source references are first resolved into payload bytes; storage-only retained paths are then cleared. It does not silently keep another full source copy. Choose retention according to the required preservation guarantee, and compare storage sizes only alongside those guarantees.

`--physical-line-ordinals` selects a verified historical DPI mapping where provenance ordinals identify physical start lines. Do not apply it to arbitrary CSV exports; multiline CSV generally requires logical-record parsing. Sealed Parquet remains queryable through the same Python/HTTP interface, and later live acquisition uses fresh compact SQLite segments. A generic catalog rebuild can discover both.
