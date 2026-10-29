<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { api } from '$lib/api';
  import { initialRange } from '$lib/query-range';
  import { ProgressiveQuery, type QueryProgress } from '$lib/progressive-query';
  import { errorMessage, quality, shown, utc } from '$lib/format';
  import type { Channel, Metadata, Observation, QueryMode, QueryRequest } from '$lib/types';
  import TimeSeries from '$lib/components/TimeSeries.svelte';
  import ObservationInspector from '$lib/components/ObservationInspector.svelte';
  let metadata = $state<Metadata | null>(null),
    selected = $state<string[]>([]),
    loading = $state(true),
    error = $state('');
  let start = $state(''),
    end = $state(''),
    timestamp = $state(''),
    mode = $state<QueryMode>('native'),
    step = $state(1),
    filter = $state('all'),
    highlight = $state(true),
    native = $state(false),
    activeChannel = $state<Channel | null>(null),
    inspected = $state<{ row: Observation; channel: Channel } | null>(null),
    search = $state(''),
    rangeNotice = $state('');
  let controller = new AbortController();
  let progress = $state<QueryProgress>({
    query: null,
    channels: [],
    series: [],
    pending: [],
    errors: {}
  });
  const queries = new ProgressiveQuery(
    (query, signal) => api.query(id, query, signal),
    (next) => {
      progress = next;
    }
  );
  let querying = $derived(progress.pending.length > 0);
  let result = $derived(
    progress.query
      ? {
          mode: progress.query.mode,
          max_points: progress.query.max_points ?? 1200,
          series: progress.series
        }
      : null
  );
  let request = $derived<QueryRequest>({
    channels: selected,
    mode,
    start: start || undefined,
    end: end || undefined,
    timestamp: timestamp || undefined,
    step_seconds: step,
    max_points: 1200
  });
  let originNs = $derived(
    result?.series
      .flatMap((s) => s.rows)
      .filter((row) => row.timestamp_ns != null)
      .map((row) => row.timestamp_ns!)
      .reduce((a, b) => (BigInt(a) < BigInt(b) ? a : b), '9223372036854775807') ?? '0'
  );
  let id = $derived(page.params.id ?? '');
  const selectedCoverage = () =>
    selected.map((key) => metadata?.coverage?.[key]).filter((c) => c?.start_ns && c?.end_ns);
  function preset(common = false) {
    const coverage = selectedCoverage();
    if (!coverage.length) {
      error = 'No known time coverage for these channels.';
      return;
    }
    const starts = coverage.map((c) => BigInt(c!.start_ns!)),
      ends = coverage.map((c) => BigInt(c!.end_ns!));
    const min = (a: bigint, b: bigint) => (a < b ? a : b),
      max = (a: bigint, b: bigint) => (a > b ? a : b);
    start = utc(starts.reduce(common ? max : min).toString());
    end = utc(ends.reduce(common ? min : max).toString());
    timestamp = start;
  }
  function saveSelection() {
    if (!progress.query) return;
    try {
      localStorage.setItem(
        `tas:${id}`,
        JSON.stringify({
          selected,
          start: progress.query.start,
          end: progress.query.end
        })
      );
    } catch {
      /* Storage restrictions do not prevent scientific queries. */
    }
  }
  function run() {
    if (controller.signal.aborted || loading) return;
    if (!selected.length) {
      error = 'Select at least one channel.';
      return;
    }
    error = '';
    inspected = null;
    rangeNotice = '';
    const query = { ...request, channels: [...selected] };
    // All panels share one evaluation instant even when latest requests are staggered.
    if (query.mode === 'latest' && !query.timestamp) query.timestamp = new Date().toISOString();
    queries.run(query);
    saveSelection();
  }
  function selectChannel(key: string, checked: boolean) {
    selected = checked ? [...selected, key] : selected.filter((channel) => channel !== key);
    if (inspected?.channel.key === key && !checked) inspected = null;
    if (!progress.query) {
      if (selected.length) run();
      return;
    }
    queries.select(selected);
    saveSelection();
  }
  async function load() {
    controller.abort();
    controller = new AbortController();
    const signal = controller.signal;
    loading = true;
    error = '';
    try {
      metadata = await api.metadata(id, signal);
      if (signal.aborted) return;
      selected = metadata.channels
        .filter((c) => ['ctd.01.temperature', 'ctd.01.pressure'].includes(c.key))
        .map((c) => c.key);
      if (!selected.length)
        selected = metadata.channels
          .filter((c) => !c.value_type.includes('array') && c.value_type !== 'text')
          .slice(0, 2)
          .map((c) => c.key);
      activeChannel = metadata.channels.find((c) => c.key === selected[0]) ?? metadata.channels[0];
      preset();
      const preview = initialRange(selectedCoverage());
      rangeNotice = '';
      if (preview) {
        start = utc(preview.start);
        end = utc(preview.end);
        timestamp = start;
        rangeNotice =
          'Showing the first minute for a quick preview. Choose Full coverage and Run query to explore the entire deployment.';
      }
      let restored = false;
      try {
        const saved = JSON.parse(localStorage.getItem(`tas:${id}`) ?? 'null');
        if (
          Array.isArray(saved?.selected) &&
          typeof saved.start === 'string' &&
          typeof saved.end === 'string'
        ) {
          selected = saved.selected.filter((key: string) =>
            metadata!.channels.some((c) => c.key === key)
          );
          start = saved.start;
          end = saved.end;
          timestamp = start;
          restored = true;
          rangeNotice = 'Saved range restored. Run query to load observations.';
        }
      } catch {
        /* stale preferences may be ignored */
      }
      loading = false;
      if (selected.length && !restored) {
        const notice = rangeNotice;
        run();
        rangeNotice = notice;
      }
    } catch (e) {
      if (!signal.aborted) error = errorMessage(e);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }
  function inspect(row: Observation, key: string) {
    const channel = metadata?.channels.find((c) => c.key === key);
    if (channel) {
      activeChannel = channel;
      inspected = { row, channel };
    }
  }
  function pan(direction: number) {
    try {
      const coverage = selectedCoverage();
      if (!coverage.length) return;
      const from = BigInt(result?.series[0]?.rows[0]?.timestamp_ns ?? coverage[0]!.start_ns!);
      const to = BigInt(result?.series[0]?.rows.at(-1)?.timestamp_ns ?? coverage[0]!.end_ns!);
      const offset = ((to - from) * BigInt(direction)) / 2n;
      start = utc((from + offset).toString());
      end = utc((to + offset + 1n).toString());
      run();
    } catch {
      error = 'Run a time range query before panning.';
    }
  }
  onMount(() => {
    void load();
    return () => {
      controller.abort();
      queries.dispose();
    };
  });
</script>

<svelte:head
  ><title>{String(metadata?.archive.deployment_name ?? 'Archive')} · TAS Explorer</title
  ></svelte:head
>
<div class="explorer-shell">
  <aside class="channel-sidebar">
    <a class="back-link" href="/">← Archive catalog</a>
    <div class="eyebrow">DEPLOYMENT</div>
    <h2>
      {String(metadata?.archive.deployment_name ?? metadata?.archive.deployment_uuid ?? 'Archive')}
    </h2>
    <div class="sidebar-search">
      <input
        aria-label="Search channels"
        bind:value={search}
        placeholder="Search instruments & channels"
      />
    </div>
    <div class="section-heading">
      <span class="eyebrow">CHANNELS</span><span class="count">{selected.length} selected</span>
    </div>
    {#if metadata}{#each metadata.instruments as instrument, i (i)}<details
          class="instrument-tree"
          open
        >
          <summary><span>◇</span> {instrument.key}<small>{instrument.role}</small></summary
          >{#each instrument.streams as stream (stream.key)}<details open class="stream-tree">
              <summary>{stream.key}</summary
              >{#each metadata.channels.filter((c) => c.stream_key === stream.key && c.key
                    .toLowerCase()
                    .includes(search.toLowerCase())) as channel (channel.key)}<div
                  class:chosen={selected.includes(channel.key)}
                  class="channel-item"
                >
                  <input
                    aria-label={channel.key}
                    type="checkbox"
                    value={channel.key}
                    checked={selected.includes(channel.key)}
                    onchange={(event) => selectChannel(channel.key, event.currentTarget.checked)}
                  /><button
                    onclick={() => {
                      activeChannel = channel;
                      inspected = null;
                    }}
                    title={channel.key}
                    ><span
                      >{channel.key.startsWith(channel.instrument_key + '.')
                        ? channel.key.slice(channel.instrument_key.length + 1)
                        : channel.key}</span
                    ><small
                      >{channel.units ?? 'units unknown'}
                      {channel.value_type.includes('array')
                        ? '· array'
                        : channel.value_type === 'text'
                          ? '· text'
                          : ''}</small
                    ></button
                  >
                </div>{/each}
            </details>{/each}
        </details>{/each}{/if}
    <div class="sidebar-foot">
      <span class="status-dot"></span>Python scientific query service<br /><small
        >Calibration & QC stay with the archive</small
      >
    </div>
  </aside>
  <main class="exploration-main">
    <div class="eyebrow">ARCHIVE / SCIENTIFIC OBSERVATIONS</div>
    <div class="page-title compact">
      <div>
        <h1>Signal explorer</h1>
        <p>Archived measurements, with their scientific context.</p>
      </div>
      <span class="utc-badge">◷ ALL TIMES UTC</span>
    </div>
    {#if error}<div class="notice error" role="alert">
        {error}<button onclick={load}>Reload archive</button>
      </div>{/if}{#if loading}<div class="empty" role="status">
        Opening archive and reading metadata…
      </div>{/if}
    {#if rangeNotice}<p class="notice" role="status">{rangeNotice}</p>{/if}
    <form
      class="query-panel"
      onsubmit={(e) => {
        e.preventDefault();
        run();
      }}
    >
      <div class="range-controls">
        <label
          >Start (UTC)<input
            bind:value={start}
            placeholder="2026-01-02T00:00:00Z"
            required={mode === 'native' || mode === 'series'}
          /></label
        ><span class="range-arrow">→</span><label
          >End (UTC)<input
            bind:value={end}
            placeholder="2026-01-02T00:00:12Z"
            required={mode === 'native' || mode === 'series'}
          /></label
        ><button type="button" class="preset" onclick={() => preset()}>Full coverage</button><button
          type="button"
          class="preset"
          onclick={() => preset(true)}>Common range</button
        >
      </div>
      <div class="query-options">
        <label
          >Query mode<select bind:value={mode}
            ><option value="native">Native observations</option><option value="at"
              >At timestamp</option
            ><option value="series">Regular series</option><option value="latest">Latest</option
            ></select
          ></label
        >{#if mode === 'at' || mode === 'latest'}<label
            >Timestamp (UTC)<input bind:value={timestamp} required={mode === 'at'} /></label
          >{/if}{#if mode === 'series'}<label
            >Step (seconds)<input
              type="number"
              min="0.000000001"
              step="any"
              bind:value={step}
            /></label
          >{/if}<button class="button primary" disabled={loading || !selected.length}
          >Run query</button
        ><a
          class="button export"
          aria-disabled={!selected.length}
          href={api.exportUrl(id, request)}
          download>↓ Export CSV</a
        >
      </div>
    </form>
    <p class="muted">
      Sensor selections update plots automatically for the current query. Apply changed time ranges
      or modes with Run query.
    </p>
    <div class="plot-toolbar">
      <div class="quality-controls">
        <label
          >QC display<select bind:value={filter}
            ><option value="all">All observations</option><option value="accepted"
              >Pass + not evaluated</option
            ><option value="1">1 · Pass only</option><option value="2">2 · Not evaluated</option
            ><option value="3">3 · Suspect only</option><option value="4">4 · Fail only</option
            ><option value="9">9 · Missing only</option></select
          ></label
        ><label class="check-label"
          ><input type="checkbox" bind:checked={highlight} /> Highlight suspect / fail</label
        ><label class="check-label"
          ><input type="checkbox" bind:checked={native} /> Native values</label
        >
      </div>
      <div class="pan-controls">
        <button aria-label="Pan earlier" disabled={!result?.series.length} onclick={() => pan(-1)}
          >←</button
        ><button aria-label="Pan later" disabled={!result?.series.length} onclick={() => pan(1)}
          >→</button
        >
      </div>
    </div>
    {#if querying}<p class="notice" role="status" aria-live="polite">
        Loading {progress.pending.length} of {selected.length} selected channels… {progress.series
          .length} ready. Completed plots appear as each channel arrives.
      </p>{/if}
    {#each progress.pending as key (key)}<div
        class="notice"
        role="status"
        aria-label={`Loading ${key}`}
      >
        Loading {key}…
      </div>{/each}
    {#each Object.entries(progress.errors) as [key, message] (key)}<div
        class="notice error"
        role="alert"
      >
        {key}: {message}<button aria-label={`Retry ${key}`} onclick={() => queries.retry(key)}
          >Retry channel</button
        >
      </div>{/each}
    {#if result?.mode === 'latest'}<p class="notice">
        Latest values are actual archived observations. Their event times appear on the chart and in
        the table; freshness is evaluated at the requested timestamp.
      </p>{/if}
    {#if native && mode !== 'native'}<div class="notice warning">
        Native values are available on archived observations. Evaluated results have no native
        sample; switch to Native observations to compare.
      </div>{/if}
    {#if !selected.length}<div class="empty">
        <h3>Select a channel to begin</h3>
        <p>Use the instrument tree to add measurements to your query.</p>
      </div>{:else if result}{#each result.series as series (series.channel)}<TimeSeries
          {series}
          {originNs}
          {native}
          {filter}
          {highlight}
          oninspect={(row) => inspect(row, series.channel)}
          onrange={(left, right) => {
            start = left;
            end = right;
            run();
          }}
        />{#if series.rows.length === 0}<div class="notice">
            No observations for {series.channel} in this interval.
          </div>{/if}{#if metadata?.channels
          .find((c) => c.key === series.channel)
          ?.value_type.includes('array') || metadata?.channels.find((c) => c.key === series.channel)?.value_type === 'text'}<p
            class="notice"
          >
            {series.channel} contains array or text values. Inspect observations below; scalar line plotting
            is unavailable.
          </p>{/if}{/each}
      <div class="qc-key" aria-label="Quality legend">
        <span>● 1 Pass</span><span>○ 2 Not evaluated</span><span>△ 3 Suspect</span><span
          >× 4 Fail</span
        ><span>— 9 Missing</span><span>∅ Unavailable</span><span class="muted"
          >Rejected observations leave gaps</span
        >
      </div>
      <details class="observation-table" open>
        <summary
          >Observation browser <span class="muted"
            >First 100 displayed points per channel · full data in CSV</span
          ></summary
        >
        <div class="table-scroll">
          <table>
            <thead
              ><tr
                ><th>Channel</th><th>Event / evaluation time · UTC</th><th>Value</th><th>Quality</th
                ><th>Method / status</th><th></th></tr
              ></thead
            ><tbody
              >{#each result.series as series (series.channel)}{#each series.rows
                  .filter((row) => filter === 'all' || (filter === 'accepted' && (row.qc === 1 || row.qc === 2)) || String(row.qc) === filter)
                  .slice(0, 100) as row, i (i)}<tr
                    ><td>{series.channel}</td><td class="mono"
                      >{utc(row.event_time_ns ?? row.timestamp_ns)}</td
                    ><td
                      >{shown(native ? row.native_value : row.value)}
                      {(native ? row.native_units : row.units) ?? ''}</td
                    ><td>{row.qc == null ? '∅ Unavailable' : `${row.qc} · ${quality[row.qc]}`}</td
                    ><td>{row.method ?? 'native'} / {row.status ?? 'observed'}</td><td
                      ><button
                        class="text-button"
                        aria-label={`Inspect observation ${series.channel} ${row.timestamp_ns}`}
                        onclick={() => inspect(row, series.channel)}>Inspect ↗</button
                      ></td
                    ></tr
                  >{/each}{/each}</tbody
            >
          </table>
        </div>
      </details>{/if}
  </main>
  {#if inspected}<ObservationInspector
      row={inspected.row}
      channel={inspected.channel}
      archiveId={id}
      qcSource={metadata?.qc_source}
      onclose={() => (inspected = null)}
    />{:else if activeChannel}<aside class="inspector" aria-label="Channel details">
      <div class="eyebrow">CHANNEL DETAILS</div>
      <h3>{activeChannel.key}</h3>
      <p class="muted">{activeChannel.standard_name ?? 'Scientific standard name unconfigured'}</p>
      <div class="detail-value">{activeChannel.units ?? 'Units unknown'}</div>
      <dl class="detail-list">
        {#each metadata?.instruments.filter((i) => i.key === activeChannel?.instrument_key) ?? [] as instrument, i (i)}<div
          >
            <dt>Instrument</dt>
            <dd>
              {instrument.manufacturer ?? 'Manufacturer unknown'}<br />{instrument.model ??
                'Model unknown'}<br />Serial: {instrument.serial_number ?? 'Unknown'}<br
              />{instrument.role}
            </dd>
          </div>
          <div>
            <dt>Sampling</dt>
            <dd>
              Nominal: {instrument.streams.find((s) => s.key === activeChannel?.stream_key)
                ?.nominal_rate_hz ?? 'Unknown'} Hz<br />Coverage estimate: {metadata?.streams?.[
                activeChannel.stream_key
              ]?.measured_hz ?? 'Unknown'} Hz
            </dd>
          </div>{/each}
        <div>
          <dt>Availability</dt>
          <dd>
            {metadata?.coverage?.[activeChannel.key]?.count ?? 0} timed observations<br />{metadata
              ?.coverage?.[activeChannel.key]?.untimed_count ?? 0} with unknown event time<br
            /><span class="mono"
              >{utc(metadata?.coverage?.[activeChannel.key]?.start_ns)}<br />{utc(
                metadata?.coverage?.[activeChannel.key]?.end_ns
              )}</span
            ><small>End exclusive · UTC</small>
          </dd>
        </div>
        <div>
          <dt>Calibration</dt>
          <dd>
            {activeChannel.calibration
              ? `${activeChannel.calibration.method} · ${activeChannel.calibration.revision}`
              : 'Unconfigured · native quantities'}
          </dd>
        </div>
        <div>
          <dt>Temporal interpretation</dt>
          <dd>
            {activeChannel.interpolation.method}<br />Max gap: {activeChannel.interpolation
              .max_gap_seconds ?? 'Unconfigured'} seconds
          </dd>
        </div>
      </dl>
      <div class="notice">{metadata?.qc_source ?? 'QC provenance unavailable'}</div>
      <details>
        <summary>QA/QC policy</summary>
        <pre>{JSON.stringify(activeChannel.qc, null, 2)}</pre>
      </details>
      <details>
        <summary>Advanced channel metadata</summary>
        <pre>{JSON.stringify(activeChannel, null, 2)}</pre>
      </details>
      <div class="notice">
        Click a plotted observation or use Inspect in the observation browser to trace its values
        and source record.
      </div>
    </aside>{/if}
</div>
