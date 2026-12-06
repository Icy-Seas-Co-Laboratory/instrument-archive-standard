# Icy Seas Telemetry Archive Standard

TAS 0.2 is a Python reference implementation for portable scientific telemetry archives. It records typed instrument events in compact SQLite and exports sealed snapshots to standard Zstandard-compressed Parquet. Native bytes, exact timestamps, configuration revisions, and calibration provenance remain available through one Python, CLI, and REST interface.

Quality control is a thin retrieval adapter: missing values and configured range bounds are checked when values are read. Flags are not stored in compact segments. Temporal QC and drift correction are outside the v0.2 scope; old 0.1 archives remain readable.

The example describes ISIIS-DPI instruments. All generated measurements and calibrations are illustrative. TAS is independent of Pelagia.

TAS Explorer has a Tauri desktop bundle with its own Python/Arrow runtime, native folder selection, and native CSV Save As. Users of the finished application need no separate Python, Node.js, or Rust installation. See [desktop builds and distribution](docs/desktop-builds.md) for native build commands, installer locations, signing, and current platform verification limits.

Versioned [retrieval analysis profiles](docs/retrieval-pipeline.md) prepare reusable outputs with unit conversions, time-window smoothing or exponential low-pass filtering, explicit interpolation or aggregation, and output quality flags. The Python backend performs every processing stage; plots, observation pages, and CSV exports use the same profile and preserve source provenance. Sparse grids use indexed lookups while dense grids stream source observations.

[Manual period flags](docs/manual-quality-review.md) let scientific reviewers mark a period on one plot and apply suspect/fail decisions to any archive channels, including hidden channels. Exact boundaries, reasons, revision history, original QC, and exported review manifests stay with the data.

Archive and policy editing has its own **Archive settings** page. The signal explorer keeps a compact profile selector and opens from published stream bounds; exact per-channel coverage is loaded on request and cached across service restarts. Estimated bounds and unknown counts remain explicitly labeled.

For a source checkout, double-click **Open TAS Explorer.command** on macOS or **Open TAS Explorer.bat** on Windows. This prepares the checkout and opens Explorer in your browser. An installed Python package with the interface included also supports `tas open`. See [opening and using Explorer](docs/explorer-launcher.md) for this browser-launch workflow.

## Install and run

Python 3.11 or newer is required. From this repository:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest

tas demo --output /tmp/tas-demo
tas validate /tmp/tas-demo
tas inspect /tmp/tas-demo
tas channels /tmp/tas-demo
tas query /tmp/tas-demo --channel ctd.01.temperature \
  --start 2026-01-02T00:00:00Z --end 2026-01-02T00:01:00Z
```

Use a new, empty output directory. The installed `tas demo` command includes its configuration and requires no external data files. Run `tas --help` and `tas <command> --help` for command options.

Install `.[parquet]` for archival export or `.[test,benchmark]` to reproduce the storage evaluation. Live SQLite recording needs neither Arrow nor a compression dependency. The bundled demo retains its explicit 0.1 configuration as a compatibility fixture.

## Read an archive

```python
from icyseas_telemetry import Archive

archive = Archive.open('/tmp/tas-demo')
print(archive.instruments())
print(archive.channels())
observations = archive.observations(
    'ctd.01.temperature',
    start='2026-01-02T00:00:00Z',
    end='2026-01-02T00:00:01Z',
)
values = archive.at(
    '2026-01-02T00:00:00.125000000Z',
    channels=['ctd.01.temperature', 'flight.01.heading'],
)
series = archive.series(
    '2026-01-02T00:00:00Z', '2026-01-02T00:00:05Z',
    step_seconds=1.0, channels=['ctd.01.temperature'],
)
print(values)
```

Time ranges include their start and exclude their end. Use explicit timezone offsets. Integer timestamps represent signed 64-bit Unix nanoseconds. Records with unknown event times remain accessible without a time filter, or through reception time queries when reception time exists. Failed observations remain stored.

`latest(channel, as_of=...)` selects the latest actual preceding observation and reports QC acceptance and age. An explicit `as_of` is useful for historical deployments: the default is current UTC time, so old observations can be stale.

## Create and populate an archive

```sh
tas init /tmp/my-deployment --config examples/isiis_dpi/instruments.toml --storage-layout compact
tas ingest /tmp/my-deployment measurements.csv --stream ctd.01.csv --retain-original
tas seal /tmp/my-deployment
tas validate /tmp/my-deployment
```

The same processing pipeline accepts live record envelopes through `tas append`; see [ingestion](docs/ingestion.md). Seal before copying an archive so segments do not depend on WAL files.

New configurations declaring `[archive] version = "0.2.0"` select compact storage automatically. Explicit 0.1 configurations keep legacy storage unless overridden. For a compact archival snapshot of an existing sealed archive:

```sh
tas compact /tmp/my-deployment --output /tmp/my-deployment-sealed --format parquet
tas validate /tmp/my-deployment-sealed
```

The input archive is preserved. Source-reference retention keeps originals once and uses verified byte slices where a source mapping is available; unmapped live payloads remain inline. The DPI conversion uses `--physical-line-ordinals` after verifying that its ordinals are physical CSV start lines. `--retention inline` retains native acquisition records but excludes skipped source-file headers, blank lines, and ancillary files.

Export defaults are **Zstandard level 3** and **five-minute event-time row groups**. Groups follow Unix-time boundaries without reordering records; very fast streams split at 65,536 rows, and missing timestamps use separate groups of at most 4,096 rows. Override the interval with `--row-group-seconds` or use `--row-group-size` for fixed row counts. Live segments rotate after one hour of acquisition time or at 128 MiB, whichever limit is reached first.

## HTTP service

```sh
tas serve /tmp/tas-demo --host 127.0.0.1 --port 8008
```

Open <http://127.0.0.1:8008/docs> for generated OpenAPI documentation. The read-only service shares the Python query service. It returns Base64 for raw payload bytes, and bounds result sizes. Authentication and public hosting are outside this MVP.

## Format and implementation

- `instruments.toml` holds instrument, parser, calibration, QC, and interpolation definitions.
- Exact configuration bytes are preserved under their SHA-256 digest in `revisions/`.
- Each stream has its own segment sequence, with one typed row per sampling event.
- Live SQLite and sealed Parquet share logical records and channel queries; formats can coexist.
- Simple calibrated values are computed lazily when the frozen transform exactly reproduces the recorded result.
- QC checks values on retrieval; true gaps remain explicit and are never filled without an interpolation policy.
- Records commit transactionally. A single local writer manages active WAL segments.
- Sealed segments have independent SHA-256 sidecars; `catalog.sqlite` can be rebuilt.
- Queries retain immediate failed or missing neighbors instead of bridging across them.

The primary flags use QARTOD-compatible meanings; this is not a claim of complete QARTOD or CF compliance. See the normative [specification](SPECIFICATION.md), [configuration guide](docs/configuration.md), [query guide](docs/querying.md), [extension guide](docs/extending.md), and [limitations](docs/limitations.md).

The project is licensed under the MIT license.

## Real deployment assessment

Use the [publisher ingestion workflow](docs/publisher-ingestion.md) for complete source preflight, versioned publisher profiles, bounded compact imports, interruption recovery, and full SQLite/Parquet reconciliation. The CLI and Explorer preserve system-clock timestamps without applying GPS correction.

The [SKQ202210S-Transect8 assessment](reference_deployments/SKQ202210S-Transect8/SOURCE_INVENTORY.md) exercises nine real publisher CSV streams. Its [conversion protocol](reference_deployments/SKQ202210S-Transect8/CONVERSION_PROTOCOL.md) explains inherited publisher headers, exact LabVIEW timestamps, explicit unknown units/calibration, batch ingestion, full reconciliation, and the scientific acceptance boundary.

The [storage evaluation](storage_evaluation/SKQ202210S-Transect8/STORAGE_ANALYSIS.md) measures the original 23.41× expansion and compares compact SQLite, sealed SQLite with Zstandard, and Parquet. [Storage architecture](storage_evaluation/SKQ202210S-Transect8/STORAGE_ARCHITECTURE.md) describes the v0.2 choices and preservation modes.

## TAS Explorer web client

[TAS Explorer](explorer/README.md) is a standalone SvelteKit client for archive registration, background historical imports, channel exploration, synchronized uPlot charts, QC/source inspection, guided creation of missing instrument configurations, and full-resolution streamed CSV. Its local operator API reuses the Python processing and query services without changing the archive format. See the [client README](explorer/README.md) for exact setup, demo, API/client startup, production and test commands.

For [large selections](docs/explorer-large-datasets.md), Explorer prepares adaptive overviews with progress and cancellation, reuses multiresolution summaries, and provides full-resolution observation pages and CSV exports without a 10,000-selection cap.
