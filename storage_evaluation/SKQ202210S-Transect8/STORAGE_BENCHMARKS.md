# Storage benchmarks: SKQ202210S-Transect8

All nine candidates reproduced the same complete selected record/observation population and the same required query outputs. Compact SQLite reduced this cohort from **206,812,490 bytes to 27,313,482 bytes**. Sealed Parquet ranged from **7,838,945 to 11,094,379 bytes**. These reductions preserve original selected payload bytes and decoded precision.

Compact SQLite is appropriate for live recording. Parquet provides direct reads of sealed data without decompressing a SQLite database to temporary storage. The measurements also show costs: compact decoding and Parquet reads are slower than the original schema for some operations. The storage improvement is not a universal latency improvement.

## Population and preservation

The controlled cohort contains **84,911 instrument sampling events**, **450,191 channel observations**, and **9,426,117 bytes of native record payloads**. It covers all nine publishers over the common half-open event-time interval **2022-07-22T02:23:49.295963760Z through 2022-07-22T02:53:49.295963760Z**. These UTC labels use the existing archive’s explicitly declared LabVIEW UTC epoch; they do not establish actual clock accuracy.

The complete source directory is **536,681,383 bytes**, with **4,812,716 events** and **25,750,239 channel observations**. The preserved original archive is **12,563,949,836 bytes**, or **23.4104×** that full source directory. Those full-deployment totals have a different denominator from the cohort ratios below.

Every candidate retains the selected native event payloads inline, source provenance, original record/sample identities and ordering, timestamps, exact typed native/scientific values, calibration references, and immutable TOML configuration revisions. No candidate additionally copies complete original CSV files. Source headers, blank lines, metadata files, and unselected source records are outside this event cohort. Consequently, these candidates preserve the selected records; they do not reconstruct entire original source files.

The production archive uses a separate once-only original-source retention mode. Its final size and full-source completeness belong in the production validation report, not in these cohort ratios. The original source directory and original archive were opened read-only throughout these benchmarks.

## Storage sizes

Total bytes include each standalone candidate’s data segments, configuration/revisions, catalog, and generated integrity sidecars. Ratios divide by **9,426,117 selected native payload bytes**, not by the full deployment’s 536,681,383 source bytes.

| Candidate | Total bytes | Ratio to selected native payloads | Reduction from A |
|---|---:|---:|---:|
| A · current SQLite | 206,812,490 | 21.9404× | 0.00% |
| B · compact SQLite | 27,313,482 | 2.8976× | 86.79% |
| C · B sealed with Zstd 6 | 8,698,818 | 0.9228× | 95.79% |
| D · Parquet Zstd 3 / 60 s | 11,094,379 | 1.1770× | 94.64% |
| D · Parquet Zstd 3 / 300 s | 8,758,538 | 0.9292× | 95.76% |
| D · Parquet Zstd 3 / 1,800 s | 8,221,475 | 0.8722× | 96.02% |
| D · Parquet Zstd 6 / 60 s | 10,643,386 | 1.1291× | 94.85% |
| D · Parquet Zstd 6 / 300 s | 8,381,192 | 0.8891× | 95.95% |
| D · Parquet Zstd 6 / 1,800 s | 7,838,945 | 0.8316× | 96.21% |

## Conversion and finalization

These are actual measured transformations of already decoded baseline data, **not live ingestion throughput**. A extracts the cohort into the original schema; B migrates A into compact events; C compresses B’s sealed SQLite files; D writes and verifies Parquet from B. C and D therefore require B staging first. The operations differ, so their events/s values must not be interpreted as interchangeable source-to-archive ingestion rates.

D conversion time includes encoding/compression and complete physical-cell round-trip verification before publication. The finalization column below is the subsequent rebuild of the candidate catalog. C copies B’s catalog during compression and has no separate catalog finalization phase.

RSS is the process’s sampled resident memory, including native allocations, sampled every 10 ms in a separate worker process. Values are absolute phase peaks in MiB; very short peaks can be missed. Raw JSON also records initial/delta RSS, process lifetime high-water RSS, CPU time, and per-file sealing details.

| Candidate | Conversion s | Events/s in this phase | Conversion peak RSS MiB | Catalog finalization s | Finalization peak RSS MiB |
|---|---:|---:|---:|---:|---:|
| A · current SQLite | 9.3270 | 9,103.8 | 51.30 | 0.1529 | 53.00 |
| B · compact SQLite | 8.4740 | 10,020.1 | 47.17 | 0.0516 | 48.89 |
| C · B sealed with Zstd 6 | 0.2775 | 306,009.0 | 41.86 | — | — |
| D · Parquet Zstd 3 / 60 s | 3.3346 | 25,463.5 | 97.25 | 0.0344 | 97.41 |
| D · Parquet Zstd 3 / 300 s | 3.0328 | 27,997.4 | 128.28 | 0.0218 | 128.41 |
| D · Parquet Zstd 3 / 1,800 s | 3.0189 | 28,126.0 | 259.77 | 0.0186 | 259.91 |
| D · Parquet Zstd 6 / 60 s | 3.4747 | 24,436.9 | 97.75 | 0.0349 | 97.86 |
| D · Parquet Zstd 6 / 300 s | 3.0616 | 27,734.2 | 131.42 | 0.0217 | 131.52 |
| D · Parquet Zstd 6 / 1,800 s | 3.1272 | 27,152.8 | 241.38 | 0.0187 | 241.53 |

## Query measurements

The latest and window operations query `ctd.01.temperature`; sequential reads traverse the entire selected `ctd.01.samples` stream. Window bounds are start-inclusive and end-exclusive. Synchronization evaluates one representative channel from each of the nine publishers at an arbitrary timestamp. All candidates use the public `QueryService` for scientific operations and the common logical record iterator for bounded sequential reads.

The actual deployment does **not** supply a validated CTD temperature calibration or documented units: this operation retrieves the latest recorded temperature quantity, not a scientifically validated calibrated temperature. Its immutable definition retains that uncertainty. The synchronization configuration is exact-only; all nine off-grid requests correctly return unavailable, rather than inventing interpolated values. Thus that timing measures neighbor lookup and policy evaluation, not nine successful interpolations.

One new process is used per candidate. Each operation runs once and then three more times. SQLite connections reopen inside API calls, including the warm repetitions. Repetitions share Python/native-library caches and an uncontrolled operating-system page cache. Operations run sequentially, so later first executions can benefit from earlier activity. No cache flushing or cold-disk claim is made. Background conversion work was also running; these are workstation measurements, not isolated service-level guarantees.

Latency below measures actual bounded reading/decoding; verification hashing is outside those intervals. Raw `wall_seconds` and CPU/RSS metrics include the bounded verification consumer as well. Full-population equivalence is verified separately.

### Warm reads

Values are the median of three repetitions, in milliseconds.

| Candidate | Latest | 1 s window | 60 s window | 1,800 s window | Nine-publisher synchronization | Entire selected CTD stream |
|---|---:|---:|---:|---:|---:|---:|
| A · current SQLite | 23.08 | 15.50 | 28.78 | 870.24 | 371.52 | 394.22 |
| B · compact SQLite | 24.60 | 15.80 | 45.59 | 2027.99 | 378.73 | 940.10 |
| C · B sealed with Zstd 6 | 24.43 | 16.79 | 46.55 | 2064.57 | 371.11 | 968.91 |
| D · Parquet Zstd 3 / 60 s | 31.85 | 23.18 | 32.65 | 1549.77 | 548.26 | 769.26 |
| D · Parquet Zstd 3 / 300 s | 42.26 | 33.17 | 41.51 | 1070.88 | 558.92 | 740.42 |
| D · Parquet Zstd 3 / 1,800 s | 118.17 | 105.35 | 116.52 | 991.24 | 1197.13 | 736.19 |
| D · Parquet Zstd 6 / 60 s | 31.24 | 22.83 | 31.73 | 1516.22 | 515.49 | 756.66 |
| D · Parquet Zstd 6 / 300 s | 41.74 | 32.62 | 41.48 | 1050.82 | 553.71 | 734.46 |
| D · Parquet Zstd 6 / 1,800 s | 119.02 | 103.76 | 112.00 | 970.70 | 1195.52 | 720.14 |

### First executions with fresh API connections

Values are milliseconds. Only the first operation starts before earlier operations have warmed that variant’s worker; “first” is not equivalent to cold storage. In particular, first Parquet use can include importing its native library.

| Candidate | Latest | 1 s window | 60 s window | 1,800 s window | Nine-publisher synchronization | Entire selected CTD stream |
|---|---:|---:|---:|---:|---:|---:|
| A · current SQLite | 43.38 | 15.17 | 28.34 | 866.60 | 376.05 | 404.00 |
| B · compact SQLite | 46.04 | 16.03 | 45.52 | 2013.33 | 375.79 | 936.60 |
| C · B sealed with Zstd 6 | 30.85 | 16.69 | 50.65 | 2119.21 | 392.88 | 978.23 |
| D · Parquet Zstd 3 / 60 s | 96.29 | 25.49 | 32.37 | 1626.03 | 565.93 | 793.85 |
| D · Parquet Zstd 3 / 300 s | 106.44 | 32.44 | 41.75 | 1095.34 | 559.41 | 748.61 |
| D · Parquet Zstd 3 / 1,800 s | 183.84 | 103.70 | 121.75 | 1088.94 | 1201.83 | 748.02 |
| D · Parquet Zstd 6 / 60 s | 95.96 | 24.50 | 32.22 | 1503.38 | 513.74 | 764.59 |
| D · Parquet Zstd 6 / 300 s | 105.94 | 32.00 | 41.39 | 1061.20 | 563.97 | 737.10 |
| D · Parquet Zstd 6 / 1,800 s | 182.31 | 103.06 | 111.50 | 979.87 | 1185.16 | 737.98 |

Candidate C additionally needs **0.14865 s** to materialize and integrity-check the complete selected SQLite population, requiring **27,313,482 temporary bytes**. This measured one-time cost is **not included in either query table**. The worker then reuses that temporary SQLite materialization for all six operations and repetitions. A standalone uncached query must account for materialization; a more selective per-segment cache was not benchmarked. Temporary materialization is deleted afterward.

## Actual streaming ingestion

Both layouts also replayed the same **84,911 native records** through real `ArchiveWriter.append` calls with **1,000-record transactions**. This phase exercises parsing, calibration, SQLite writes, batching, and catalog updates. Original event/receive timestamps and provenance are supplied; acquisition wall times and newly allocated local IDs are fresh. It retains inline payloads and does not duplicate complete source files.

Append time includes bounded reads from the representative input archive. Setup, explicit sealing, and verification are measured separately and excluded from append throughput. “Before sealing” includes live SQLite/WAL files. Both complete payload hashes/counts and first/last scientific observations for every channel matched the input cohort.

| Live layout | Events | Append wall s | CPU s | Events/s | Append peak RSS MiB | Seal s | Bytes before sealing incl. WAL | Bytes after sealing |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| legacy | 84,911 | 14.1573 | 13.9886 | 5,997.7 | 65.06 | 1.6865 | 244,503,621 | 208,328,662 |
| compact | 84,911 | 12.1735 | 12.1577 | 6,975.1 | 57.44 | 0.3040 | 31,828,242 | 27,068,387 |

C and D share compact SQLite staging for live recording; separate C/D live-ingest figures would duplicate that pipeline. Their compression/sealing costs are measured in the conversion table. Fresh acquisition metadata means the live replay sizes need not exactly equal the identity-preserving cohort conversion sizes.

## Scientific equivalence and QC scope

All nine variants passed complete logical comparisons covering **every selected record and all 450,191 channel observations**, including native bytes, typed values, original IDs/order, timestamp representations, calibration provenance, individual supported QC outcomes, and exact configuration revisions. All six query outputs also matched A. The final read-only timing pass reused those complete unchanged-artifact proofs and compared every required query result again; reader source hashes are recorded in `benchmarks.json`.

B/C/D persist no QC flags, evaluation states, or per-test QC rows. Retrieval computes missing/nonfinite and explicitly configured single-value range checks from frozen channel definitions. The DPI configuration has no validated physical range thresholds, so its observed results are missing checks plus explicit scientific-review/not-evaluated status. Rate-of-change, flatline, drift detection, and correction are outside this adapter. Genuine configured interpolation/age/distance violations can report a data gap; an off-grid request under an unconfigured exact-only policy does not itself establish a gap.

Actual DPI equivalence alone cannot validate unknown calibrations or demonstrate successful interpolation. The automated synthetic fixture separately verifies native input **2,000 → 15 °C**, a calibrated **16.5 °C** linear interpolation, missing QC 9, range-failure QC 4, duplicate timestamps, acquisition order differing from event order, and unchanged native byte payloads across A/B/C/D. Dedicated byte-level slicing/fingerprint fixtures also exercise NUL and 0xff bytes. Those coefficients and units belong to the explicitly synthetic fixture.

Focused automated verification: **6 tests passed** in `tests/test_storage_benchmark.py`. Full deployment validation and the complete repository test results are reported separately.

## Interpretation and production choice

The largest Parquet groups gave the smallest cohort, but narrow reads and synchronization were substantially slower. Zstd 6 / 1,800 s used 7,838,945 bytes, while its warm latest lookup took 119.02 ms and synchronization took 1,195.52 ms. Zstd 6 / 300 s used 8,381,192 bytes with 41.74 ms latest and 553.71 ms synchronization. The 300-second experiment is a useful balance within this measured cohort.

Compact SQLite keeps indexed live access and avoids an additional decompression cache, while still using 2.8976× the selected raw payload bytes. Its 30-minute scientific window and full-record sequential decode were slower than A. The generic Python metadata/QC decoding adapter contributes CPU work; the measurements do not isolate a causal attribution for every latency difference. Parquet similarly trades columnar decompression and adapter work against much smaller sealed storage. Its ability to project requested columns directly is preferable to requiring a full SQLite materialization for every uncached sealed read.

At matching group policies, Zstd 6 reduced cohort size by approximately **4.1–4.7%** versus Zstd 3. Extra measured conversion time was about **0.03–0.14 s** for this cohort; decode differences are small enough that these runs do not establish a universal speed ranking. Level 6 is a useful option rather than a scientific requirement.

**The production conversion uses fixed 4,096-row Parquet groups with Zstd level 3.** That is a simple bounded row-count policy, approximately 256–258 seconds at the dominant CTD rate, and is **not the benchmark’s per-stream 300-second grouping or level 6**. Lower-rate publishers cover different durations per 4,096 rows. These cohort results support the compact-live/Parquet-sealed architecture, but do not claim exact production latencies or full-archive size before production reconciliation finishes.

## Evidence and reproducibility

Primary machine evidence:

- [All final measurements, query results, logical fingerprints, and reader code hashes](../benchmark_1800s/benchmarks.json).
- [Selected population and exact original segment identities](../benchmark_1800s/population.json).
- [Actual live-writer measurements and validation signatures](../streaming_ingestion/streaming_ingestion.json).
- [Full deployment storage diagnosis](diagnosis.json).
- [Benchmark implementation](../../src/icyseas_telemetry/storage_benchmark.py) and [automated tests](../../tests/test_storage_benchmark.py).

Runtime: Python 3.14.7, SQLite 3.53.4, PyArrow 23.0.1, zstandard 0.25.0, psutil 7.2.2; macOS arm64, 16 logical CPUs, 128 GiB physical memory. Dependencies are local; benchmark execution makes no network requests. RSS is reported in MiB, byte sizes in exact bytes, latencies in milliseconds, and phase durations in seconds.

Run from the repository root after installing the project and benchmark dependencies in `.venv`. Output directories must be new and empty:

```sh
.venv/bin/python -m icyseas_telemetry.storage_benchmark \
  --baseline reference_deployments/SKQ202210S-Transect8/archive \
  --output storage_evaluation/reproduced_1800s \
  --duration-seconds 1800 --repeats 3

.venv/bin/python -m icyseas_telemetry.storage_benchmark \
  --streaming-from storage_evaluation/reproduced_1800s/A_current_sqlite \
  --output storage_evaluation/reproduced_streaming

.venv/bin/python -m pytest -q tests/test_storage_benchmark.py
```

After reader-only code changes, repeat the nine access measurements without rebuilding unchanged candidates or repeating the complete logical scans:

```sh
.venv/bin/python -m icyseas_telemetry.storage_benchmark \
  --output storage_evaluation/reproduced_1800s --access-only --repeats 3
```

This access-only mode requires a prior successful full comparison and explicitly marks reuse of its complete logical proofs. It rechecks query equivalence across all candidates. If candidate data or configuration changed, rebuild into a new directory instead.

The candidate archives are self-contained for the selected inline-record population. They do not require the original source directory for queries. Production source-reference retention is validated independently against all complete original files.
