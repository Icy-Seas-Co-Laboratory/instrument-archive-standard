# Source inventory

Full read-only scan: **577 files**, **536,681,383 bytes**, **4,812,716 timestamped records**.

All CSV files were decoded strictly as UTF-8. Per-file SHA-256, physical and logical counts, headers, row widths, native time endpoints, and line endings are recorded in `inventory.json`. Non-CSV metadata is inventoried but excluded from ingestion. Source file membership, sizes and modification times were unchanged during the scan.

Headers belong to publishers. Blank first lines in rolling files do not erase the publisher schema. Every file was checked for all encountered header variants and record widths.

| Publisher | Files | Records | Data widths | Header variants |
|---|---:|---:|---|---:|
| AD1216 Publisher | 6 | 49,877 | 7 | 1 |
| Altimeter Publisher | 13 | 282,156 | 2 | 1 |
| CTD 1 Publisher | 228 | 1,604,960 | 7 | 1 |
| CTD 2 Publisher | 227 | 1,604,451 | 7 | 1 |
| Flowmeter Publisher | 32 | 800,413 | 3 | 1 |
| Fluorometer 1 Publisher | 5 | 88,515 | 7 | 1 |
| Fluorometer 2 Publisher | 5 | 88,351 | 7 | 1 |
| GPS Publisher | 19 | 99,821 | 18 | 1 |
| Inclinometer Publisher | 41 | 194,172 | 9 | 1 |

`schemas.json` records observed headers verbatim, numeric ranges, missing/nonfinite/text values and bounded examples. Header text is evidence, not proof of units, calibration or sensor identity. Numeric extrema are float64 descriptive summaries. Original timestamp tokens and source bytes remain authoritative.

The directory contains only publisher CSV exports and one `.DS_Store` metadata file; no calibration files, deployment logs, instrument configuration, original NMEA sentences, or image timestamps were found. There are no CSV extension/content mismatches. Every CSV contains one publisher stream. Full-width consistency and raw header evidence are in the machine-readable outputs.

Checksums are compared only where the export supplies both received and computed values; this is comparison of exported text, not independent checksum recomputation. GPS contains only GPGGA rows in this deployment; these are decoded CSV fields rather than complete original NMEA sentences.
