# Extending TAS

Keep raw preservation, deterministic interpretation, and simple interfaces ahead of new processing features. A format or processing change must not reinterpret existing archived rows silently.

## Add a parser

Implement a `RecordParser` subclass in `parsers.py`, overriding `_decode(payload, result)` according to the existing examples. The shared `parse` entry point preserves payload bytes, normalizes exceptions into invalid-record diagnostics, and accepts explicit external event times. Produce a `ParsedRecord` with typed `fields`, `event_time_ns`, `source_timestamp`, `source_sequence`, `diagnostics`, `valid`, and `payload_encoding`. Missing absolute time must remain null.

Add the parser type and its explicit metadata fields to `ParserConfig`, validate references and bounds, and register its class in `make_parser`. Add any required file framing in ingestion. Do not accept arbitrary expressions or Python import paths in TOML. Parser instances may hold causal state, such as NMEA date context; ensure replay from committed payloads restores that state after restart. Configuration must carry information needed to resume independently, which is why CSV column names are explicit.

Test good records, malformed records, byte preservation, missing and duplicate timestamps, streamed/file parity, and restart behavior. If malformed input can no longer establish record boundaries, preserve the remaining bytes with explicit diagnostics instead of dropping them silently.

## Add processing

Calibration methods belong in `calibration.py`, with corresponding explicit validated coefficient models and tests. Bind device and channel identity and define interval endpoints. Preserve native values separately. QC belongs in `qc.py`: return each test's primary flag and diagnostic reason, use causal acquisition-order history, and make state reproducible by replay. A test requiring future observations should be a separate derived processing workflow rather than changing live behavior.

Interpolation belongs in `interpolation.py` and uses immediate unfiltered neighbors supplied by storage. New methods must specify accepted value types, boundary handling, QC rejection, gap limits, duplicate tie rules, and provenance. Do not silently bridge failed observations.

## Evolve the format

Update the specification and schema version when stored meaning or structure changes. Keep configuration bytes and processing versions traceable, introduce explicit migrations when needed, and retain old-reader failure modes that explain incompatibility. `catalog.sqlite` remains an index that can be rebuilt from immutable segment metadata and configuration snapshots. Keep authoritative semantics out of private catalog-only tables.

Before releasing a change, run unit and integration tests, create and validate the demo, build/install a wheel outside the source directory, query the HTTP app, and open a copied sealed archive. Do not add external services for functions that remain practical in the standard library.
