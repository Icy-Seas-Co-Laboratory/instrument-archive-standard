# Configuration

`instruments.toml` is the authoritative human-readable document. The complete [ISIIS-DPI example](../examples/isiis_dpi/instruments.toml) includes seven instruments, including two independently identified CTDs. Load and validate it with:

```python
from icyseas_telemetry.config import load_config
config = load_config('examples/isiis_dpi/instruments.toml')
print(config.channels()['ctd.01.temperature'])
```

Models reject unknown fields, unsupported types, duplicate keys and UUIDs, unsafe keys, invalid bounds, and incorrect calibration bindings. Keys use letters, digits, dots, underscores, and hyphens, start with a letter or digit, and cannot contain `..`. Stream keys and channel keys must begin with their instrument key and a dot. Stream and channel keys are distinct global names.

## Archive, instrument, and stream

The archive requires `deployment_uuid`, `deployment_name`, and `platform_name`; declare `format = "icyseas-tas"`, `version = "0.2.0"` for new compact deployments, and `time_reference = "UTC"`. Existing `version = "0.1.0"` configurations remain readable and default to legacy live storage. An explicit `storage_layout="compact"` in `Archive.create` opts an old configuration into compact storage without changing its immutable bytes. `format.json` records storage layout/retention; instrument and scientific interpretation stay in TOML. Optional `description` and `metadata` tables carry descriptive information.

Each `[[instruments]]` has `key`, `device_uuid`, `installation_uuid`, `role`, optional `manufacturer`, `model`, `serial_number`, optional description/metadata, and one or more nested `[[instruments.streams]]` definitions. A device UUID identifies the physical device; an installation UUID identifies an installation. Once known, an existing UUID cannot change manufacturer, model, or serial number across revisions. Unknown values may be enriched later without pretending that the device changed. A replacement device needs new device and installation UUIDs.

A stream declares `key`, `uuid`, `clock_id`, `timestamp_basis`, optional positive `nominal_rate_hz`, optional nonnegative `timestamp_uncertainty_ns`, parser configuration, and channels. Timestamp bases are `device`, `GPS` (also `gps`), `acquisition`, `reception`, `reconstructed`, or `unknown`. Clock IDs are descriptive identities; they do not synchronize devices. Nominal rates never create missing event times.

## Parsers

`[instruments.streams.parser]` selects `type = "csv"`, `"jsonl"`, `"binary"`, or `"nmea"`.

- CSV: `delimiter` is one character; `has_header` defaults to true; `fieldnames` must explicitly list column names even when a header is present, so parser restarts are reproducible. `types` maps field names to types and must explicitly declare numeric native fields used by channels. `missing_values` defaults to `["", "NA", "NaN"]`.
- JSONL: `paths` maps decoded names to simple dot-separated object paths, such as `message = "event.message"`. `types` declares decoded field types and is required for numeric channel fields. Unmapped timestamp fields may be read directly from the object.
- Binary: declare `record_length`, `endian = "little"` or `"big"`, and `[[instruments.streams.parser.fields]]` entries containing `name`, zero-based byte `offset`, numeric `type`, and optional `count` (default 1). Fields must fit the record and cannot overlap. Count greater than one produces an array.
- NMEA: RMC and GGA sentences accept multiple talker prefixes. Checksum and fix validation are built in. No executable parser expressions or importable plugin paths are accepted.

For CSV/JSONL/binary, `timestamp_field` names an internal timestamp. An omitted `timestamp_unit` means ISO 8601 text with an explicit offset; numeric timestamps require `timestamp_unit = "s"`, `"ms"`, `"us"`, or `"ns"`. `sequence_field` optionally identifies a native sequence. External per-record times are supplied during ingestion. Missing internal and external times stay missing.

## Channels and types

Each `[[instruments.streams.channels]]` requires `key`, `input_field`, and `value_type`. Omit `units` when genuinely unknown; it validates as null, which differs from dimensionless units `"1"`. Manufacturer/model can likewise be omitted. Document the evidence and missing metadata rather than inventing values. Optional `standard_name` records a CF-style scientific name; its vocabulary is not externally certified. `physical` defaults to false and explicitly records whether native or calibrated values have physical meaning. Unknown calibration does not turn instrument counts into a physical quantity.

Supported types are `float32`, `float64`, signed and unsigned `int8`, `int16`, `int32`, `int64`, `uint8`, `uint16`, `uint32`, `uint64`, `text`, and numeric array names with `_array`, such as `float32_array`. Binary parser count establishes fixed array size. Native and output types must agree on numeric versus text and scalar versus array shape. With no calibration or an identity calibration, `value_type` must exactly match the native type, including width and signedness; silent numeric casts are rejected. Affine/polynomial output must explicitly use `float64` or `float64_array`, matching the scientific result, whether stored or derived lazily. NMEA intrinsic defaults are `float64` for navigation quantities, `int32` for `fix_quality`/`satellites`, and `text` for textual fields; choose matching channel types. Integer and array representations retain native types. Use `float64` or `float64_array` for nonidentity calibration. Use units such as `degree_Celsius`, `dbar`, `degrees_north`, `degrees_east`, or `count` consistently; no unit conversion engine is included.

## Calibration

A nested `[instruments.streams.channels.calibration]` contains `id`, `device_uuid`, `channel_key`, `method`, `coefficients`, `input_units`, `output_units`, and `revision`. Output units must match the channel units, and the device/channel bindings must match exactly.

- `identity`: no coefficients, `y = x`.
- `affine`: coefficients `[a, b]`, `y = a*x + b`.
- `polynomial`: coefficients `[c0, c1, ...]`, `y = c0 + c1*x + c2*x² + ...`.

Optional `valid_from` and `valid_until` are explicit-offset ISO strings or integer nanoseconds. Applicability is start-inclusive and end-exclusive. If a bounded calibration cannot be checked because event time is missing, or if its interval does not include the event, the derived value is missing with a diagnostic; the native value remains stored. Arrays apply the same transform elementwise. No configured calibration returns native values and a null calibration revision. Compact storage retains the native typed value and may omit a duplicate derived value when the frozen deterministic calibration reproduces it exactly. Retrieval verifies lazy calibration revision/applicability; custom materialized values remain stored when they differ.

The CTD examples use illustrative affine transformations: CTD 1 maps count 1000 to 5 °C with `[0.01, -5]`; CTD 2 maps the same count to 8 °C with `[0.02, -12]`. These are demonstration coefficients, not validated commercial calibrations.

## QC and interpolation

In v0.2 compact archives, QC is a sample-local retrieval adapter applied after calibration. No QC flags, per-test rows, or temporal state are stored with each observation. The immutable channel revision controls missing-value checks and optional `qc.gross_range` (`fail = [min,max]`, optional narrower `suspect`). Gross-range thresholds currently configure scalar numeric channels; arrays receive missing checks. Missing checks also cover text/arrays. Boundary thresholds are inclusive; only exceeding a bound produces its flag. Missing values have flag 9; `qc.status="not_evaluated"` adds explicit scientific-review flag 2. Do not invent physical bounds to fill configuration fields.

`qc.rate_of_change` and `qc.flatline` fields remain accepted for legacy configuration compatibility. Their stored v0.1 results remain readable, but compact retrieval does not execute those temporal tests. Acquisition gaps are evaluated separately through configured retrieval limits and reported as `data_gap`; a nominal sample rate does not imply an acceptable gap.

`[instruments.streams.channels.interpolation]` declares `method`, default `none`; `allowed_qc_flags`, default `[1,2]`; and optional `period`, default 360. `linear` and `circular_linear` require positive `max_gap_seconds`. `nearest` requires nonnegative `max_distance_seconds`; `previous` requires nonnegative `max_age_seconds`. `max_age_seconds` also controls staleness for `latest`. Arrays and text support exact, nearest, and previous selection, but cannot use scalar interpolation or numeric QC tests. Choose explicit finite limits for scientific use.

See [SPECIFICATION.md](../SPECIFICATION.md) for reproducible QC and interpolation algorithms.

## Revisions

Edit the active TOML between appends. The writer validates it, checks identities, seals active segments, preserves exact bytes under a new digest, and begins new segments. For clarity this MVP rotates all active streams when any configuration changes. Old samples retain the units and processing policy from their own immutable revision. Reprocessing means building a fresh archive from retained source files or native payloads; historical products are never silently rewritten.

## Historical LabVIEW exports

Use `timestamp_format = "labview"` with `timestamp_field`. Declare `timestamp_utc_offset_seconds = 0` only when interpreting standard LabVIEW UTC seconds from 1904-01-01. The conversion subtracts 2082844800 seconds using exact decimal arithmetic. An absent offset leaves UTC event time null, with native timestamp text retained. Nonzero offsets subtract that many seconds from the source clock; they require independent evidence. Neither an offset nor UTC normalization corrects clock drift or receiver latency.

`integrity_equal_fields = ["received_checksum", "computed_checksum"]` compares two exported field values (case-insensitive text). A mismatch preserves the record with invalid status and materializes no samples. This does not recompute a checksum from an unavailable original frame.

Set `[instruments.streams.channels.qc] status = "not_evaluated"` when scientific QC has not been configured/validated. Its explicit scientific-review test returns 2; missing values still receive 9. The backward-compatible `configured` default aggregates the tests actually configured. See the [real reference deployment](../reference_deployments/SKQ202210S-Transect8/INSTRUMENT_MAPPING.md).
