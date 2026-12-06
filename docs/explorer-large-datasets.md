# Explore large datasets

Explorer accepts selections containing more than 10,000 observations or regular-series evaluations. Select the time range you need and choose **Run query**. The plot draws an overview; the observation browser and CSV exports provide the full requested resolution.

## Plot an entire deployment

Choose **Full coverage**, then **Run query**. Results load channel by channel. Large queries run in background workers and report how many values have been processed. **Cancel query** stops pending work and keeps previous plots visible. Previous plots are labeled while a replacement query is loading or has been cancelled.

The plot budget follows the chart width, usually about 1,000–3,000 points per channel, with a shared budget when many channels are selected. An overview retains selected original observations and evaluated values, including extrema and representatives of quality/gap boundaries. It is not an average or a replacement scientific dataset. The plot reports how many points it represents and whether quality observations were omitted. Zoom in or use the full-resolution browser to inspect individual values.

Drag over a plot to select a smaller interval. Explorer retrieves more detail for that interval. A first query over millions of observations can take minutes to prepare; a reusable summary makes repeated views and contained zooms much faster. First opening a long deployment still starts with a short preview rather than immediately scanning its entire history.

## Browse actual observations

The **Observation browser** reads full-resolution data independently of the overview. Choose **Browse channel**, select 100, 250, or 1,000 rows per page, then use **Next page** and **Previous page**. Quality filters apply to the source query, so accepted or failed records are not limited to whichever points happen to appear on the plot.

Choose **Inspect** on any row to see its exact timestamps and source identity. Duplicate timestamps remain distinct observations. If the archive changes while browsing, return to **First page** to start a new consistent selection.

The browser follows the chosen query mode: **Native observations** displays acquired measurements; **Regular series** displays evaluations at the exact requested interval. Changing plot detail does not change that interval or turn an interpolated value into a native measurement.

## Export every requested value

Choose **Export CSV** to prepare a full-resolution file. Explorer shows progress and provides **Cancel export** while it works. When ready, the CSV downloads normally; **Download CSV again** repeats the download while its temporary result remains available.

CSV includes every observation in the requested native range, or every evaluation on the requested regular grid. Plot reduction, the plot point budget, and display quality/native-value toggles do not truncate the export. Native and evaluated values retain their existing units, QC, and provenance fields. Exact timestamps are preserved as integer nanoseconds.

Preparing an export uses temporary disk space in the workspace's query-cache area. Results are temporary: they expire after 30 minutes, may be replaced by newer exports when the bounded queue fills, and are removed on normal application shutdown. Save the downloaded file wherever you want to keep it. Original archive and acquisition files remain unchanged.

## Summary storage and developer interfaces

Summaries are disposable, fingerprinted caches outside the scientific archive. They record a hierarchy of source-bound blocks and are invalidated when relevant archive/configuration files change. Repeated native views can reuse coarser blocks and reread the partial edge blocks. A small zoom reads original observations when necessary to return every selected point. Cache failures fall back to reading the archive; summaries never become authoritative measurements.

The plot-summary cache retains up to 32 files within a 256 MiB target, with bounded concurrent builders. Export files are separate from that summary budget and need enough free disk space. Plot jobs use two workers; CSV preparation uses one worker. Requests and page sizes remain bounded even though total selections are no longer capped at 10,000.

The browser-facing API adds per-archive `query/start`, `query/jobs/{job_id}`, `observations`, and `exports` endpoints. Existing synchronous `query` and streamed `export.csv` remain available. `Archive.iter_series()` supports a bounded-memory iterator over an exact grid for Python callers. The materialized `Archive.series()` and individual low-level observation pages keep their existing safety limits.

This changes delivery and display behavior. It adds no GPS correction, calibration, QC policy, or implicit resampling of a requested grid.
