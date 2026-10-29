# TAS Explorer

A standalone SvelteKit / Svelte 5 / TypeScript client for local TAS archives. uPlot renders interactive, synchronized channel panels. Python remains authoritative for archive storage, parsing, calibration, QC and temporal interpretation.

## Quick start

Requirements: Python 3.11+, Node 22.12+ (or Node 24), npm. Commands below start from the **repository root**. Use three terminals for the long-running services.

### 1. Install and create a demonstration archive

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test,parquet]'
npm --prefix explorer ci
mkdir -p .tas-explorer/archives .tas-explorer/imports .tas-explorer/state
.venv/bin/tas demo --output .tas-explorer/archives/demo
```

`tas demo` requires a new output directory. It creates the existing reproducible 12-second, seven-instrument compatibility archive: CTD channels, spectra, flight measurements, navigation and logs, including missing samples and failed QC. The bundled demo intentionally declares TAS 0.1.0; the client also reads compact TAS 0.2 SQLite and sealed Parquet archives. Parquet needs the optional `parquet` dependency.

### 2. Start the TAS API

```sh
.venv/bin/tas explorer \
  --archive-root .tas-explorer/archives \
  --import-root .tas-explorer/imports \
  --state-root .tas-explorer/state \
  --host 127.0.0.1 --port 8008
```

API schema and interactive documentation: <http://127.0.0.1:8008/docs>. This management API supplements the existing single-archive, read-only `tas serve` command. **Use `tas explorer` for this client**. Run one API process: its single background worker owns the import queue. Registry and job status survive restart on disk. A queued/running job interrupted by restart becomes explicitly `interrupted`; it is never silently resumed or registered.

### 3. Start TAS Explorer

```sh
cd explorer
cp .env.example .env
npm run dev -- --host 127.0.0.1 --port 5573
```

The API defaults to port **8008**. Development, preview, and `npm start` default to client port **5573**; explicit CLI flags or `PORT` can override them.

Open <http://127.0.0.1:5573>. `TAS_API_URL=http://127.0.0.1:8008` is private, server-side configuration. The browser uses `/api/tas/*`; SvelteKit forwards requests and streams CSV responses without loading exports into browser memory. Configuration and import-job request bodies are bounded to 1 MiB to accommodate grouped selections; other requests retain the 64 KiB limit. No CORS configuration is required.

### 4. Register and explore

At **Archives**, select `demo` under **Existing archive**, then **Validate & register**. Open the resulting card with **Open explorer**. Temperature and pressure are initially selected, in separate unit panels.

- Check or uncheck channels in the instrument tree to add or remove plots immediately. New channels load automatically for the currently applied query, while completed plots and other in-flight channels are preserved. Change time ranges or query modes and choose **Run query** to apply them.
- Results arrive channel by channel, with at most two requests in flight from this view. Loading indicators identify pending channels; a failed channel can be retried independently. Each displayed channel retains its complete scientific query result and point budget. A single large channel may still take several seconds; this is progressive delivery between channels rather than streaming partial observations within a channel.
- Replacing a query, removing a pending channel, or leaving the page aborts unwanted requests and sends a best-effort explicit cancellation message. The API checks cancellation cooperatively during read-side work; an executing storage operation is allowed to finish. Old responses cannot overwrite a newer range.
- Deployments longer than five minutes initially query only the first minute. Saved selections and time ranges are restored without automatically rerunning an expensive query; choose **Run query** to load them.
- Catalog browsing uses file-change fingerprints and cached summaries rather than full validation. Changed archives and registrations from older servers show **Validation not current** until you choose **Revalidate archive**. Full integrity validation is explicit and may take several minutes; it does not hold the shared jobs/catalog lock.
- Metadata counts and coverage use exact storage aggregates and a bounded cache that invalidates when archive files change. The first metadata read of a large archive can take several seconds; subsequent reads reuse the result. Full-range plotting and full-resolution exports still read the requested scientific observations.
- Enter UTC ISO timestamps with explicit offsets, up to nine fractional digits. Intervals include the start and exclude the end.
- Drag a chart selection to query that range at a finer resolution. Use arrow buttons to pan or presets to reset. Hover crosshairs synchronize across panels.
- Use **QC display** to filter observations; rejected samples leave gaps. Toggle **Native values** to compare raw quantities with scientific values. Native quantities retain their own units.
- Click an observation on a chart, or **Inspect** in the observation browser, to see timestamps, QC tests, calibration, source identities and a bounded original-record preview. Interpolated estimates and held values identify their supporting observations.
- **At timestamp** evaluates channel policies at one instant. Try `2026-01-02T00:00:00.025000000Z` to see CTD interpolation. **Regular series** evaluates an explicit grid. **Latest** returns the last actual sample, its event time and age at the requested evaluation time. Leave the latest timestamp blank to evaluate freshness against current UTC.
- **Export CSV** streams the requested query at full requested resolution, independently of display QC filters, native-value visibility, and plot point budgets. CSV includes native/scientific values, units, flags, method/status and provenance.

An alternative registration command, while the API runs:

```sh
curl --fail-with-body -X POST http://127.0.0.1:8008/explorer/archives \
  -H 'Content-Type: application/json' -d '{"path":"demo"}'
```

### 5. Exercise historical ingestion

From the repository root, prepare a configured source file:

```sh
cp examples/isiis_dpi/instruments.toml .tas-explorer/imports/instruments.toml
.venv/bin/python - <<'PY'
from pathlib import Path
Path('.tas-explorer/imports/ctd.csv').write_text(
    'timestamp,temperature_count,salinity,pressure\n'
    '2026-01-02T00:00:00.000000001Z,1000,34,10\n'
    '2026-01-02T00:00:00.050000001Z,1001,34.1,10.1\n'
)
PY
```

Open **Ingestion**, choose an unused portable archive name such as `operator-demo`, configuration `instruments.toml`, source `ctd.csv`, and stream `ctd.01.csv`. Choose **Start import job**. The worker uses the existing `Archive.create`, `ArchiveWriter.ingest`, batch, seal and validate pipeline. Polling displays source progress, record counts, warnings, errors and validation. Completed archives register automatically. Reload the page to confirm persisted results. Additional configured source/stream pairs can be added to the same job.

Names start with a letter or digit and contain only letters, digits, underscores or hyphens (80 characters maximum). Paths are selected relative to configured server roots. Absolute paths, traversal, symlinks and internal archive symlinks are rejected. Discovery is bounded to 5,000 entries and eight levels; archive tree validation to 100,000 entries. Sources remain on the server. There are no browser uploads.

## Create a missing instrument configuration

TAS uses the canonical filename **`instruments.toml`** (plural). At **Ingestion**, the configuration setup opens automatically if no valid configuration was found. You can also choose **Create configuration** when another configuration already exists.

1. Use the folder browser to select source files. **Select all files** selects every discovered file; each **folder checkbox** selects all descendants recursively. Partially selected folders have an indeterminate checkbox. Folders can be expanded/collapsed, and search filters the visible tree. Selection applies to all descendants even when collapsed or filtered. **Clear selection** clears the entire selection. When no configuration exists and the sources have one clear top-level deployment folder, supported files in that folder are selected automatically.
2. Inspection starts automatically after selection settles. Python examines at most 256 KiB and 100 data records per file, for up to **1,000 files and 128 stream groups**. Compatible files in the same parent folder share a stream, so rolling chunks do not become separate instruments. Different folders retain distinct instrument identities even when their schemas match. Incompatible schemas remain separate; headerless chunks inherit a verified folder schema only when compatible. Unrecognized files are shown explicitly and must be excluded or supplied with a documented parser.
3. Explorer fills deployment labels from the folder context and generates a draft. Review the platform and the prominently displayed time choices. A unique ISO field with explicit timezone offsets can be configured automatically. Unambiguous numeric `Time`/`Timestamp` fields are suggested without guessing the epoch: explicitly choose Unix units, LabVIEW with an independently justified UTC offset, or keep event time unknown. **Time interpretation for selected streams** applies a declared clock interpretation to compatible timestamp fields in one action. A known clock convention is a user choice, not evidence of synchronization.
4. Validation and TOML generation run automatically as choices change, using the actual TAS configuration model and parsers. Expand **Review fields, units and framing** to edit included channels, field types, missing-value tokens and known instrument metadata. Missing tokens apply to text fields too; disable `NA` when it is a real region/code. Units written literally in header brackets are copied with source evidence; other units stay unknown. Generated UUIDs are provisional. Mismatched headers/types/timestamps, missing selected JSON paths and demonstrable JSON decimal precision loss block creation. Stale probe responses and previews cannot replace the current selection.
5. Choose **Create & use configuration**. This saves the actual validated TOML file inside the import root, preserving its reviewed bytes and identities. `instruments.toml` is suggested when free; existing configurations are never overwritten. Every selected file is mapped to its generated stream, with per-file CSV framing options for repeated headers, headerless chunks and leading blank lines. The import form shows stream/file counts; choose an archive name and **Start import job**. No manual Inspect or Preview steps are needed. Generated TOML and detailed validation evidence remain available in a disclosure.

For an existing configuration, the import form also provides the folder browser. Select a folder or all files, choose **Map selected files to stream**, then **Apply stream**. Existing generated mappings retain their per-file framing. Individual mappings remain editable in a secondary disclosure (the first 20 are rendered to keep large selections responsive).

Defaults deliberately add **no calibration, scientific range thresholds, nominal acquisition rate, unit conversions, or interpolation**. Channels have `physical = false`, `qc.status = "not_evaluated"`, and interpolation `method = "none"`. Folder/file names do not establish physical units, scientific standard names, or device identity. Literal bracketed header units are source-reported evidence; they do not establish calibration or scientific validity. Missing/nonmissing values therefore retain flags 9/2 until reviewed scientific policies are provided outside this creation workflow. Units can be entered when supported by deployment documentation; entering a unit does not invent a calibration.

The wizard supports CSV and JSONL schema creation, including bounded nested JSON paths. Binary layouts, NMEA setup, ambiguous JSON keys, and unsupported encodings need an explicit configuration based on documentation; the interface explains these limitations instead of inventing a parser. It does not repair an existing archive with missing authoritative metadata, or provide a general TOML editor. Use the resulting configuration to build a new archive through the existing ingestion pipeline. JSON numeric decimal tokens can exceed the existing parser’s binary64 precision; selected observations that demonstrably lose decimal digits are rejected by setup rather than silently accepted. Sampling cannot certify an entire source file: ingestion reads every record and reports parser diagnostics, while retaining original source records.

## Production build

From the repository root:

```sh
npm --prefix explorer run build
cd explorer
TAS_API_URL=http://127.0.0.1:8008 \
  HOST=127.0.0.1 PORT=5573 ORIGIN=http://127.0.0.1:5573 npm start
```

Open <http://127.0.0.1:5573>. `adapter-node` emits the standalone Node server under `explorer/build`. Production does not automatically read `.env`; pass environment variables explicitly, or use `node --env-file=.env scripts/start.mjs`. Keep the Python API running separately. For a reverse proxy, set `ORIGIN` to the actual client-facing origin. Neither service includes public authentication or multi-tenancy; this is a local operator application.

## Tests and checks

From the repository root:

```sh
.venv/bin/python -m pytest -q
npm --prefix explorer run check
npm --prefix explorer run lint
npm --prefix explorer run test
npm --prefix explorer exec -- playwright install chromium
npm --prefix explorer run test:e2e
npm --prefix explorer run build
TAS_E2E_PRODUCTION=1 npm --prefix explorer run test:e2e
```

If `npm exec --prefix` is unavailable, run `cd explorer && npx playwright install chromium`. The browser suite expects the repository `.venv`; it starts isolated Python and Vite servers on ports **8011** and **5174**, recreates `explorer/.e2e`, and stops its servers when finished. These explicit test ports override the application defaults; they must be free. Do not put personal data in `.e2e`. Python integration tests use actual TAS archives, including compact/legacy, Parquet where installed, duplicate nanoseconds, large payloads, late/missing data, QC, imports, interrupted jobs and path-security cases. Vitest covers timestamp precision, the API boundary, display gaps/QC and the inspector component. Playwright exercises actual UI-to-Python flows, with transport fixtures only for disconnected/failed-job states. Screenshots are saved under [`docs/screenshots`](docs/screenshots).

## Architecture and verified backend inventory

The existing Python implementation was inspected before adding the client:

- `archive.py` exposes `Archive`; `query.py` owns bounded observations, records, `at`, `series`, and `latest`.
- `storage.py`, `compact.py`, and `columnar.py` implement legacy/compact SQLite and sealed Parquet reads. Compact archives retain one deployment `instruments.toml`, immutable revisions and independent stream segments. No new archive format or materialized channel tables are added.
- `config.py`, `parsers.py`, `calibration.py`, `qc.py`, and `interpolation.py` remain the scientific authority. Compact QC is evaluated on retrieval; legacy reads retain archived QC. The adapter does not implement new QC tests or calibration.
- `ingestion.py` supplies historical file ingestion and live `append`/`append_envelope` through the same pipeline. The pre-existing `api.py` exposes read-only `/v1/archive`, `/v1/channels`, `/v1/records`, `/v1/observations`, `/v1/at`, `/v1/series`, and channel latest endpoints, with generated OpenAPI. It did not provide discovery, registration, import jobs, bounded plot queries or CSV.
- Existing CLI, pytest, compact/storage/processing/query/validation tests remain in place.

New code is isolated:

| Location                                           | Responsibility                                                                                                                               |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/icyseas_telemetry/explorer_management.py`     | Root-limited discovery, validated registry, single-worker persistent import jobs                                                             |
| `src/icyseas_telemetry/explorer_config.py`         | Folder/schema grouping, bounded source inspection, conservative automatic drafts, actual-parser validation, exclusive configuration creation |
| `src/icyseas_telemetry/explorer_queries.py`        | Scientific query projection, bounded display resolution, metadata, exact source lookup, streamed CSV                                         |
| `explorer/src/lib/api.ts` and `types.ts`           | Typed frontend adapter and centralized errors; types follow exercised Python responses                                                       |
| `explorer/src/routes/api/tas/[...path]/+server.ts` | Private-backend proxy and streamed response forwarding                                                                                       |
| `explorer/src/lib/components`                      | Reusable uPlot panel and observation inspector                                                                                               |
| `explorer/src/lib/plot-data.ts`                    | Display-only coordinate conversion and gap/visibility handling                                                                               |

Management endpoints are `/explorer/{archives,candidates,jobs}`. Configuration creation adds POST `/explorer/configurations/probe`, `/explorer/configurations/preview`, and `/explorer/configurations`. Per-archive science endpoints are `/explorer/archives/{id}/{metadata,query,record,export.csv}`. OpenAPI models validate request bodies; response types were written against actual integration responses because several backend metadata/provenance fields are deliberately extensible dictionaries. The original `/v1` API and its integer timestamp contract are unchanged. Explorer JSON converts all nanosecond fields, including nested supporting times, to decimal strings; CSV writes exact decimal nanoseconds. Browser code uses `BigInt` until conversion to relative chart seconds. Scientific integers outside JavaScript’s safe numeric range likewise cross Explorer JSON as exact decimal strings with encoding annotations; they are visible exactly in tables/CSV and explicitly omitted from numeric plots. A shared origin aligns channel cursors without converting epoch nanoseconds into imprecise JavaScript numbers.

Resolution queries scan paged observations on the server and retain bounded bucket candidates: first/last values, extrema, QC anomalies and gaps. At most the requested budget (default 1,200, maximum 10,000) is returned per channel. Dense anomalies can exceed the display budget: the response reports omitted flags, and run boundaries break lines across omitted quality changes. This is a display projection; exports never use it. Unknown timestamps cannot be positioned on a chart. Metadata reports their count; an unbounded native export (API without start/end) retains untimed observations with blank event timestamps.

## Limits and operational details

- No telemetry processing runs in JavaScript. Available calibration, QC and interpolation policies are exactly those the existing TAS implementation supports. The primary flags use QARTOD-compatible meanings, without claiming complete QARTOD compliance.
- Native plotting is event-time based. There is no live push/WebSocket view; rerun queries to see appended observations. Catalog listing refreshes validation, coverage and counts. Unreadable/deleted registrations remain visible with diagnostics and explicitly last-known metadata.
- Unit panels currently contain one channel each. If archived revisions change a channel’s units within the selected range, its line plot is explicitly suppressed; inspect per-observation units or narrow the range. Array/spectral and text channels are available in the observation browser and raw/decoded inspector; scalar line plotting is explicitly unavailable for them.
- The observation browser shows the first 100 displayed points per channel. Point budgets apply to plot responses, not CSV. Hover displays millisecond labels for readability; exact nanoseconds remain in tables, inspector, API models and exports.
- Measured sample rate is a coverage estimate `(timed records - 1) / coverage duration`, including gaps, rather than a verified acquisition cadence. Unknown manufacturer, serial, calibration and units remain labeled unknown/unconfigured.
- Import concurrency is one worker with at most eight active/queued jobs and 1,000 source mappings per job. Progress counts may be provisional during a batch; failed jobs reconcile durable counts. Failed/interrupted output directories remain unregistered for diagnosis. Choose a new name when retrying. No cancellation, automatic retry, resume, distributed queue or job scheduling is provided.
- Registration validation and exact channel coverage scan archive data and can be expensive for large deployments; no mandatory processing cache is introduced. Native plotting uses bounded-memory keyset pages, with decoder iteration for more than one page of identical timestamps. Record lookup may scan a segment to find the exact record. Payload previews are capped at 16 KiB; Parquet decoding may materialize an individual stored record before truncation.
- The archive must remain under its configured root. Symlink-based archive layouts are intentionally unsupported. Registered archive/source filesystem mutation while a request is running is outside this single-operator MVP.
- CSV exports the complete requested mode/range and quality annotations, even when the UI hides observations. It does not silently interpolate rejected samples. Plot regular grids retain the core API limit of 10,000 evaluated values across selected channels and reject excessive grids before evaluating them; choose a larger step or smaller range. Regular-grid export explicitly evaluates the requested scientific temporal policy; native export contains actual archived measurements.
- There are no uploads, general TOML editing, cloud-storage management, public accounts, custom dashboards, spectral analysis or instrument drivers.
