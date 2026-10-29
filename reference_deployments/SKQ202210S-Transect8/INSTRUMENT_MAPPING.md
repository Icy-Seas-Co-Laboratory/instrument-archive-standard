# Instrument and channel mapping: SKQ202210S-Transect8

The source contains nine independently exported publisher streams. These names identify acquisition publishers; they do not establish physical sensor manufacturer, model, serial number, or verified device identity. The registry uses reproducible UUID5 values derived from deployment name, publisher key, and identity role. Moving an archive preserves these identities; creating a different deployment changes them. Replacing a sensor behind one publisher would require an independently documented physical identity and installation history.

## Verified source structure

Every telemetry file is comma-delimited text with CRLF line endings. A publisher schema appears in some files; other files begin with a blank line and immediately continue records. The importer resolves the publisher schema independently of each file's first line, recognizes exact repeated headers, retains header and blank bytes in source provenance, and checks every record's field count. The original spelling `FDOM Wavelenfth` and `AccelrationX [milliG]` is preserved in metadata. Canonical parser names simplify queries without rewriting source bytes.

| Publisher directory | TAS instrument | Stream | Fields including time | Nonblank header files / files |
|---|---|---|---:|---:|
| AD1216 Publisher | `ad1216.01` | `ad1216.01.samples` | 7 | 2 / 6 |
| Altimeter Publisher | `altimeter.01` | `altimeter.01.samples` | 2 | 6 / 13 |
| CTD 1 Publisher | `ctd.01` | `ctd.01.samples` | 7 | 8 / 228 |
| CTD 2 Publisher | `ctd.02` | `ctd.02.samples` | 7 | 8 / 227 |
| Flowmeter Publisher | `flowmeter.01` | `flowmeter.01.samples` | 3 | 7 / 32 |
| Fluorometer 1 Publisher | `fluorometer.01` | `fluorometer.01.samples` | 7 | 2 / 5 |
| Fluorometer 2 Publisher | `fluorometer.02` | `fluorometer.02.samples` | 7 | 2 / 5 |
| GPS Publisher | `gps.01` | `gps.01.samples` | 18 | 3 / 19 |
| Inclinometer Publisher | `inclinometer.01` | `inclinometer.01.samples` | 9 | 15 / 41 |

All other files for these publishers start with a blank first line; this is not evidence of a missing schema for the stream. A source-wide scan and the inventory establish consistency beyond the representative evidence below. There are no verified binary instrument records, complete NMEA sentence records, calibration files, severity-tagged application events, or image acquisition times in the provided tree. `.DS_Store` files are filesystem metadata, explicitly accounted for separately from telemetry.

## Field mappings

Column numbers are one-based. Column 1 in every stream is `labview_timestamp`, retained as exact text and used for time interpretation, rather than duplicated as a scientific channel. All 58 remaining fields are available as typed native channels, including contextual attributes and integrity diagnostics. A missing units field in TOML means unknown; it does not mean dimensionless. No `standard_name` is assigned without enough evidence to validate quantity and units.

| Publisher | Column | Exact source heading | Channel | Type | Documented units | Kind |
|---|---:|---|---|---|---|---|
| `AD1216 Publisher` | 2 | `Raw Oxygen [V]` | `ad1216.01.oxygen_voltage` | `float64` | V | engineering_quantity |
| `AD1216 Publisher` | 3 | `Raw PAR [V]` | `ad1216.01.par_voltage` | `float64` | V | engineering_quantity |
| `AD1216 Publisher` | 4 | `Raw pH [V]` | `ad1216.01.ph_voltage` | `float64` | V | engineering_quantity |
| `AD1216 Publisher` | 5 | `Raw Redox [V]` | `ad1216.01.redox_voltage` | `float64` | V | engineering_quantity |
| `AD1216 Publisher` | 6 | `Received Checksum` | `ad1216.01.received_checksum` | `text` | Unknown / separate attribute | integrity_diagnostic |
| `AD1216 Publisher` | 7 | `Computed Checksum` | `ad1216.01.computed_checksum` | `text` | Unknown / separate attribute | integrity_diagnostic |
| `Altimeter Publisher` | 2 | `Altitude` | `altimeter.01.altitude` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 1 Publisher` | 2 | `Temperature` | `ctd.01.temperature` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 1 Publisher` | 3 | `Conductivity` | `ctd.01.conductivity` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 1 Publisher` | 4 | `Pressure` | `ctd.01.pressure` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 1 Publisher` | 5 | `Depth` | `ctd.01.depth` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 1 Publisher` | 6 | `Salinity` | `ctd.01.salinity` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 1 Publisher` | 7 | `Sound Velocity` | `ctd.01.sound_velocity` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 2 Publisher` | 2 | `Temperature` | `ctd.02.temperature` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 2 Publisher` | 3 | `Conductivity` | `ctd.02.conductivity` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 2 Publisher` | 4 | `Pressure` | `ctd.02.pressure` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 2 Publisher` | 5 | `Depth` | `ctd.02.depth` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 2 Publisher` | 6 | `Salinity` | `ctd.02.salinity` | `float64` | Unknown / separate attribute | reported_quantity |
| `CTD 2 Publisher` | 7 | `Sound Velocity` | `ctd.02.sound_velocity` | `float64` | Unknown / separate attribute | reported_quantity |
| `Flowmeter Publisher` | 2 | `Horizontal Speed` | `flowmeter.01.horizontal_speed` | `int64` | Unknown / separate attribute | reported_quantity |
| `Flowmeter Publisher` | 3 | `Vertical Speed` | `flowmeter.01.vertical_speed` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 1 Publisher` | 2 | `Chlorophyll Wavelength` | `fluorometer.01.chlorophyll_wavelength` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 1 Publisher` | 3 | `Chlorophyll` | `fluorometer.01.chlorophyll_signal` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 1 Publisher` | 4 | `FDOM Wavelenfth` | `fluorometer.01.fdom_wavelength` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 1 Publisher` | 5 | `FDOM` | `fluorometer.01.fdom_signal` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 1 Publisher` | 6 | `Phycocyanin Wavelength` | `fluorometer.01.phycocyanin_wavelength` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 1 Publisher` | 7 | `Phycocyanin` | `fluorometer.01.phycocyanin_signal` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 2 Publisher` | 2 | `470nm` | `fluorometer.02.wavelength_470` | `int64` | nm | reported_attribute |
| `Fluorometer 2 Publisher` | 3 | `470 Scattering` | `fluorometer.02.scattering_470` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 2 Publisher` | 4 | `532nm` | `fluorometer.02.wavelength_532` | `int64` | nm | reported_attribute |
| `Fluorometer 2 Publisher` | 5 | `532 Scattering` | `fluorometer.02.scattering_532` | `int64` | Unknown / separate attribute | reported_quantity |
| `Fluorometer 2 Publisher` | 6 | `650nm` | `fluorometer.02.wavelength_650` | `int64` | nm | reported_attribute |
| `Fluorometer 2 Publisher` | 7 | `650 Scattering` | `fluorometer.02.scattering_650` | `int64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 2 | `Message Type` | `gps.01.message_type` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 3 | `UTC DateTime` | `gps.01.utc_time_of_day` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 4 | `Latitude` | `gps.01.latitude_native` | `float64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 5 | `Latitude Hemisphere` | `gps.01.latitude_hemisphere` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 6 | `Longitude` | `gps.01.longitude_native` | `float64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 7 | `Longitude Hemisphere` | `gps.01.longitude_hemisphere` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 8 | `Quality` | `gps.01.quality` | `int64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 9 | `Number of Satellites` | `gps.01.satellites` | `int64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 10 | `Horizontal Dilution Precision` | `gps.01.hdop` | `float64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 11 | `Antenna Altitude` | `gps.01.antenna_altitude` | `float64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 12 | `Antenna Altitude Unit` | `gps.01.antenna_altitude_unit` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 13 | `Undulation` | `gps.01.undulation` | `float64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 14 | `Undulation Unit` | `gps.01.undulation_unit` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 15 | `Age` | `gps.01.age` | `float64` | Unknown / separate attribute | reported_quantity |
| `GPS Publisher` | 16 | `Age Unit` | `gps.01.age_unit` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 17 | `Station ID` | `gps.01.station_id` | `text` | Unknown / separate attribute | reported_attribute |
| `GPS Publisher` | 18 | `Checksum` | `gps.01.checksum` | `text` | Unknown / separate attribute | integrity_diagnostic |
| `Inclinometer Publisher` | 2 | `AccelrationX [milliG]` | `inclinometer.01.acceleration_x` | `float64` | milliG | engineering_quantity |
| `Inclinometer Publisher` | 3 | `AccelerationY [milliG]` | `inclinometer.01.acceleration_y` | `float64` | milliG | engineering_quantity |
| `Inclinometer Publisher` | 4 | `AccelerationZ [milliG]` | `inclinometer.01.acceleration_z` | `float64` | milliG | engineering_quantity |
| `Inclinometer Publisher` | 5 | `Roll [deg]` | `inclinometer.01.roll` | `float64` | deg | engineering_quantity |
| `Inclinometer Publisher` | 6 | `Pitch [deg]` | `inclinometer.01.pitch` | `float64` | deg | engineering_quantity |
| `Inclinometer Publisher` | 7 | `Temperature [deg C]` | `inclinometer.01.temperature` | `float64` | deg C | engineering_quantity |
| `Inclinometer Publisher` | 8 | `Received Checksum` | `inclinometer.01.received_checksum` | `text` | Unknown / separate attribute | integrity_diagnostic |
| `Inclinometer Publisher` | 9 | `Computed Checksum` | `inclinometer.01.computed_checksum` | `text` | Unknown / separate attribute | integrity_diagnostic |

## Evidence and scientific interpretation

- `AD1216 Publisher/AD1216 Publisher-2022-07-21 18-23-43.543.csv:1-2`: header explicitly labels four raw voltage inputs `[V]`. First oxygen voltage is `2.561660561660561`; it is not a dissolved oxygen concentration. PAR, pH, and redox also remain voltages, with no inferred transfer function.
- `Altimeter Publisher/Altimeter Publisher-2022-07-21 18-07-07.274.csv:1-2`: `Altitude` has no unit or sensor model. First value `000.000` decodes as 0.0; the original padded spelling survives in the raw source record.
- `CTD 1 Publisher/CTD 1 Publisher-2022-07-21 16-10-10.215.csv:1-2`: six named quantities; the first temperature is `12.4745000000000008`, conductivity `0.24257999999999999`, and pressure `-0.214`. None of their units is stated. Plausible conventional units and observed value ranges do not justify silently asserting units or calibration.
- `CTD 2 Publisher/CTD 2 Publisher-2022-07-21 16-10-12.579.csv:1-2`: independent publisher, same field schema, first temperature `12.9720999999999993`. It has a distinct registry identity rather than being merged with CTD 1.
- `Flowmeter Publisher/Flowmeter Publisher-2022-07-21 18-07-09.011.csv:1-2`: signed, zero-padded horizontal/vertical values `-00086,00085` map to integers -86 and 85. No speed unit or conversion coefficient is documented.
- `Fluorometer 1 Publisher/Fluorometer 1 Publisher-2022-07-21 18-13-46.003.csv:1-2`: alternating wavelength and signal fields `695,170,460,55,680,47`. The wavelength unit and signal units are unstated. Signal channels do not assert chlorophyll/FDOM/phycocyanin concentration, counts, or calibration.
- `Fluorometer 2 Publisher/Fluorometer 2 Publisher-2022-07-21 18-13-47.679.csv:1-2`: explicit headings `470nm,470 Scattering,532nm,532 Scattering,650nm,650 Scattering`. Wavelength attributes have source-documented nm; scattering signal units remain unknown.
- `GPS Publisher/GPS Publisher-2022-07-21 18-07-13.021.csv:1-2`: message type `GPGGA`, time-of-day `020718.47`, latitude `5747.40990099999998,N`, longitude `14729.7420770000008,W`. The coordinates resemble NMEA degrees/minutes notation; these native fields are deliberately not presented as decimal latitude/longitude. Separate unit fields contain `M` and `seconds`; they remain queryable source attributes rather than being replaced by assumptions. `UTC DateTime` contains no date in these rows. Complete NMEA sentences and their original checksum framing cannot be reconstructed reliably from the export.
- `Inclinometer Publisher/Inclinometer Publisher-2022-07-21 16-12-31.752.csv:1-4`: source states `milliG`, `deg`, and `deg C`; first acceleration X is `945.249999999999999`, roll `0.074`, and temperature `10.0999999999999996`. Third data row checksums are `5C,5C`, establishing the need to preserve checksum text rather than force decimal parsing.
- `CTD 1 Publisher/CTD 1 Publisher-2022-07-21 18-30-54.993.csv:1-2`: first line is blank, followed directly by a seven-column observation; skipping the first nonblank row as a presumed header would lose data.

`physical=true` is used only when the source explicitly documents physical units (AD voltages, inclinometer quantities, and fluorometer 2 wavelength attributes). It denotes the recorded physical quantity, not validated sensor calibration. CTD, altitude, flow, and fluorometer signal channels remain available as reported quantities with `physical=false` until units and calibration are reviewed. Text attributes and diagnostics are queryable context, not scientific measurements. No identity calibration object is manufactured: absence of a calibration means the archived typed value is unchanged from the source numeric value.

## Timing, QC, and interpolation policy

The user identifies column 1 as LabVIEW time. Native decimal seconds are retained exactly; Decimal conversion avoids rounding through float seconds. The committed pilot registry explicitly declares the LabVIEW UTC epoch interpretation with offset zero. This supplies UTC indexing, without correcting clock bias or claiming clock discipline. For example, `3741300434.105721` renders as `2022-07-22T02:07:14.105721Z`, while the same row's GPS UTC time-of-day is `02:07:18.47`, about 4.364279 seconds later. The filename labels `2022-07-21 18-07-13.021` differ by approximately eight hours and are not event timestamps. Date/clock uncertainty remains documented in `TIMING_ANALYSIS.md`.

`build_configuration(..., labview_utc_offset_seconds=None)` instead produces a native-only registry: event times are absent and time-range/synchronization queries cannot include those records. Zero offset is an explicit operator interpretation, not a default inference from filenames. Never add an eight-hour correction merely to align filename labels.

No validated calibration certificates or scientific QC thresholds were supplied. Only missing-value assessment is configured; finite present data with no scientific tests carry QARTOD 2 (not evaluated), missing values carry 9. Source parsing/field-count/checksum comparisons are integrity diagnostics and do not make a scientific value QARTOD-good. Received/computed checksum agreement compares two exported strings; the original checksum algorithm cannot be independently recomputed from these CSV columns. A mismatch must remain visible and exclude affected values from scientific materialization, while preserving original records and contextual provenance.

Every channel has `method="none"`: exact timestamp matches remain meaningful, while synchronized estimates and regular-grid interpolation are unavailable pending review. Proposed review directions are scalar linear interpolation for continuous physical channels, nearest for uncalibrated integer signals, no interpolation for wavelength/quality/checksum attributes, and an explicit attitude-wrap convention before interpolating angles. Native coordinate encodings require a documented coordinate transformation before any spatial interpolation. No maximum gap, nearest distance, hold age, or freshness limit is inferred from a median sampling interval. Scientific review must choose these limits using acquisition gaps, intended analysis, QC eligibility, and clock uncertainty. Eligible flags are explicitly [1, 2], preserving the distinction between good and not evaluated.

A latest *reported* temperature query is supported after time interpretation. A latest *validated calibrated* CTD temperature is not justified by this evidence. Original records and selected intervals are available. A 1 Hz multichannel scientific series and image synchronization require additional scientific policies and image timing evidence. The dataset contains no image timing information or application event stream; an empty events result is not a recovered log.
