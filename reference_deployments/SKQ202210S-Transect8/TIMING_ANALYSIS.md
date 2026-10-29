# Timing analysis

The first column is interpreted as **LabVIEW seconds since 1904-01-01**. Native seconds are converted exactly to integer 10 ns ticks for this profile. This is representation precision and does not establish actual clock resolution, UTC accuracy, or synchronization accuracy. No UTC/timezone assumption is applied by the native profile. The pilot archive separately declares the LabVIEW UTC epoch (offset 0), following the user’s clock identification; clock accuracy remains unverified. Native dates below have no timezone suffix and must not be treated as UTC observations.

Files are traversed by publisher and lexical filename order. Intervals include cross-file boundaries. Duplicate counts cover the entire publisher, and nonincreasing counts concern adjacent records. Percentiles use nearest rank. Gaps exceeding max(1 s, 10 × median interval) are diagnostics only, not scientific QC thresholds.

| Publisher | First native date | Last native date | Median interval (s) | Duplicate excess | Backward | Diagnostic gaps |
|---|---|---|---:|---:|---:|---:|
| AD1216 Publisher | 2022-07-22T02:23:49.29596376 | 2022-07-23T06:06:57.29585600 | 1.99982023 | 0 | 0 | 1 |
| Altimeter Publisher | 2022-07-22T02:07:07.99775696 | 2022-07-23T06:07:12.73980379 | 0.35443401 | 0 | 0 | 5 |
| CTD 1 Publisher | 2022-07-22T00:10:10.40489101 | 2022-07-23T06:07:19.36398983 | 0.06289816 | 0 | 0 | 20 |
| CTD 2 Publisher | 2022-07-22T00:10:12.75578880 | 2022-07-23T06:07:17.65940618 | 0.06289816 | 0 | 0 | 20 |
| Flowmeter Publisher | 2022-07-22T02:07:09.32641077 | 2022-07-23T06:07:11.05978918 | 0.12480021 | 0 | 0 | 13 |
| Fluorometer 1 Publisher | 2022-07-22T02:13:49.10897016 | 2022-07-23T06:07:01.78333902 | 1.12750816 | 0 | 0 | 1 |
| Fluorometer 2 Publisher | 2022-07-22T02:13:50.05383778 | 2022-07-23T06:07:00.22386217 | 1.12989521 | 0 | 0 | 1 |
| GPS Publisher | 2022-07-22T02:07:14.10572100 | 2022-07-23T06:06:53.78447819 | 1.00035524 | 0 | 0 | 1 |
| Inclinometer Publisher | 2022-07-22T00:12:32.81699896 | 2022-07-23T06:07:14.43565178 | 0.50119686 | 0 | 0 | 13 |

GGA GPS time-of-day minus native clock time-of-day: median **4.02284596 s**, p01 **3.69193384 s**, p99 **4.35083315 s** (99,821 messages). GGA carries no date; the difference is folded to ±12 h. This residual includes source clock disagreement and device/transport delay; it is not a correction estimate. A UTC epoch interpretation is a separate explicit deployment choice. Filenames must not override first-column record timestamps.

Hourly median residual changes from 4.3500931 s in native hour 2022-07-22T02:00:00.00000000 to 3.68662903 s in 2022-07-23T06:00:00.00000000 (change -0.66346407 s). This is evidence of relative clock drift and/or changing latency, and limits precise synchronization. It does not validate a constant bias correction. Image timestamp data were not present, so image synchronization could not be tested.

`timing.json` includes hourly GPS/native residual summaries to distinguish clock drift from a constant offset, all file-boundary intervals, exact native endpoints, percentile summaries, largest intervals, and duplicate/backward counts. A discontinuity may represent stopped acquisition, a device issue, or a different recording session; interpretation requires deployment context.
