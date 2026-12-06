# Synthetic ISIIS-DPI deployment

Run `ias demo --output /tmp/ias-demo` after installation. The resulting deployment is sealed and self-contained; `ias validate /tmp/ias-demo` checks it. The generator uses deterministic formulas and no random inputs. Event coverage is approximately 12 seconds beginning 2026-01-02T00:00:00Z, with an earlier GPS sentence to demonstrate midnight context.

| Instrument / stream | Rate | Native content |
| --- | --- | --- |
| `ctd.01.csv` | 20 Hz | timestamp, temperature count, salinity, pressure |
| `ctd.02.csv` | 20 Hz | independent device, serial, and temperature calibration |
| `fluorometer.01.csv` | 1 Hz | three unsigned count channels |
| `acs.01.binary` | 10 Hz | synthetic fixed 256-byte spectral frames |
| `flight.01.csv` | 5 Hz | flow, heading, roll, pitch, yaw |
| `gps.01.nmea` | about 1 Hz | GN/GP RMC and GGA sentences |
| `system.01.jsonl` | event-driven | structured event message/level, plus live append |

CTD 1 temperature is `0.01*count-5` °C. CTD 2 temperature is `0.02*count-12` °C. The device UUID and channel key bind each calibration independently. These affine transformations demonstrate traceable processing and do not represent verified instrument calibrations. Salinity, pressure, flight quantities, and GPS values are explicitly declared already physical; fluorometer/spectrum values remain native counts.

Both CTD streams include a gross-range/rate failure at sample ordinal index 30, a duplicate event timestamp at index 50, a late observation at 70, a rate anomaly at 80, a missing temperature at 90, a gap from omitted indexes 100–129, and a flatline at 140–154. These are zero-based generator indexes, prior to omitted records. Failures remain in sample tables. The 1.5-second omitted interval exceeds the one-second interpolation gap limit.

Heading begins 359°, then 1° at the next flight sample. Evaluating midway (00:00:00.100Z) returns 0° using circular interpolation. Linear scalar interpolation would yield 180°, which is why the declared periodic rule matters.

GPS begins with an undated GGA that must remain without absolute event time, then a dated RMC at 2026-01-01 23:59:59 UTC and a GGA at midnight resolved to January 2. Invalid-fix and bad-checksum records are included and retained without materialized scientific values. The system log includes a malformed JSON line and an explicit live record whose reception timestamp is 50 ms after its device event time.

## Synthetic binary layout

This is an IAS test layout, **not an authentic commercial ACS specification**:

| Byte interval | Type | Meaning |
| --- | --- | --- |
| `[0,8)` | little-endian signed int64 | UTC Unix event nanoseconds |
| `[8,256)` | 62 little-endian float32 values | illustrative spectrum counts |

Python encoding is `struct.pack('<q62f', timestamp_ns, *spectrum)`. Spectrum element `band` in frame `i` is `i + band/100`. Raw frames are preserved byte-for-byte in `records.native_payload`; observations expose a typed 62-element numeric array. The channel uses nearest selection, never linear interpolation of arrays.

Source files are retained under digest-prefixed relative names in `sources/`. The configuration is also bundled in the installed Python package so the demo can run outside the repository. Review [configuration](../../docs/configuration.md) before replacing these definitions with real instrument protocols, units, clocks, calibration certificates, and QC thresholds.
