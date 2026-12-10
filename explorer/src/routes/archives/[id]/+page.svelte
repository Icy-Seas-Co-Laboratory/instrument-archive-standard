<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { api } from '$lib/api';
  import { timestampNs } from '$lib/manual-flags';
  import { initialRange } from '$lib/query-range';
  import { ProgressiveQuery, type QueryProgress } from '$lib/progressive-query';
  import { errorMessage, utc } from '$lib/format';
  import type {
    AnalysisProfile,
    Channel,
    Metadata,
    ManualFlagSnapshot,
    Observation,
    QueryMode,
    QueryRequest,
    TransformationFormula
  } from '$lib/types';
  import AnalysisProfilePicker from '$lib/components/AnalysisProfilePicker.svelte';
  import {
    readAppliedAnalysis,
    readExplorerPreferences,
    writeAppliedAnalysis,
    writeExplorerPreferences,
    type AppliedAnalysis
  } from '$lib/archive-preferences';
  import ManualFlagEditor from '$lib/components/ManualFlagEditor.svelte';
  import TimeSeries from '$lib/components/TimeSeries.svelte';
  import ObservationInspector from '$lib/components/ObservationInspector.svelte';
  import ObservationBrowser from '$lib/components/ObservationBrowser.svelte';
  import ExportControl from '$lib/components/ExportControl.svelte';
  import { displayBudget } from '$lib/display-budget';
  import { transformationChannels } from '$lib/transformation-settings';
  let archiveMetadata = $state<Metadata | null>(null),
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
  let flagMode = $state(false),
    manualOpen = $state(false);
  let flagSelection = $state<{ start: string; end: string; channel?: string } | undefined>();
  let flagDraft = $state<{ start: string; end: string; channels: string[] } | undefined>();
  let manualSnapshot = $state<ManualFlagSnapshot | null>(null),
    manualNotice = $state('');
  function flagsChanged(snapshot: ManualFlagSnapshot) {
    manualSnapshot = snapshot;
    const previous = progress.query ? structuredClone($state.snapshot(progress.query)) : null;
    queries.clear();
    inspected = null;
    if (previous) {
      manualNotice = 'Refreshing the last executed query with the saved manual flag revision…';
      void queries.run({
        ...previous,
        channels: [...selected],
        manual_flags_revision: snapshot.revision
      });
    } else {
      manualNotice = 'Manual flags saved. Select Run query to retrieve observations.';
    }
  }
  function selectRange(left: string, right: string, channel: string) {
    if (flagMode) {
      const stored = archiveMetadata?.channels.some((item) => item.key === channel);
      flagSelection = { start: left, end: right, ...(stored ? { channel } : {}) };
      manualOpen = true;
    } else {
      start = left;
      end = right;
      run();
    }
  }
  let controller = new AbortController();
  let analysis = $state<AnalysisProfile | null>(null);
  let formulas = $state<TransformationFormula[]>([]);
  let virtualChannels = $derived(
    transformationChannels(analysis?.transformations, archiveMetadata?.channels ?? [], formulas)
  );
  let metadata = $derived.by((): Metadata | null => {
    if (!archiveMetadata) return null;
    if (!virtualChannels.length) return archiveMetadata;
    const coverage = { ...archiveMetadata.coverage };
    for (const channel of virtualChannels) {
      const stream = archiveMetadata.streams[channel.stream_key];
      coverage[channel.key] = {
        start_ns: stream?.start_ns ?? null,
        end_ns: stream?.end_ns ?? null,
        count: null,
        status: stream?.start_ns != null && stream.end_ns != null ? 'estimated' : 'unknown'
      };
    }
    return {
      ...archiveMetadata,
      channels: [...archiveMetadata.channels, ...virtualChannels],
      coverage
    };
  });
  async function loadFormulaLabels(signal: AbortSignal) {
    try {
      const response = await api.transformations(id, signal);
      if (!signal.aborted) formulas = response.formulas;
    } catch (error) {
      if (!signal.aborted) {
        formulaNotice = `Formula details could not be loaded. ${errorMessage(error)}`;
      }
    }
  }
  let formulaNotice = $state('');
  function chooseComparison() {
    if (!archiveMetadata) return;
    const stored = new Set(archiveMetadata.channels.map((channel) => channel.key));
    const keys = (analysis?.transformations ?? []).flatMap((step) => [
      ...Object.values(step.inputs).filter((key) => stored.has(key)),
      step.output
    ]);
    selected = [...new Set(keys)];
    requiresRun = true;
    inspected = null;
    queries.clear();
    native = mode === 'native';
    profileNotice = 'Recipe inputs and outputs selected. Run query to compare them.';
    saveSelection(true);
  }
  let appliedState = $state<AppliedAnalysis | null>(null);
  let requiresRun = $state(false);
  let profileNotice = $state('');
  let detailedLoading = $state(false);
  let rangeLoading = $state(false);
  let detailedController: AbortController | undefined;
  let plotArea: HTMLElement;
  let plotWidth = $state(800);
  let progress = $state<QueryProgress>({
    query: null,
    channels: [],
    series: [],
    pending: [],
    errors: {}
  });
  const queries = new ProgressiveQuery(
    (query, signal, onprogress) => api.query(id, query, signal, onprogress),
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
    ...(manualSnapshot ? { manual_flags_revision: manualSnapshot.revision } : {}),
    ...(analysis ? { analysis } : {}),
    channels: selected,
    mode,
    display_values: native && mode === 'native' ? 'raw' : 'processed',
    start: start || undefined,
    end: end || undefined,
    timestamp: timestamp || undefined,
    step_seconds: step,
    max_points: displayBudget(plotWidth, selected.length)
  });
  let originNs = $derived.by(() => {
    const times =
      result?.series
        .flatMap((series) => series.rows)
        .flatMap((row) => (row.timestamp_ns == null ? [] : [row.timestamp_ns])) ?? [];
    if (times.length) return times.reduce((a, b) => (BigInt(a) < BigInt(b) ? a : b));
    try {
      return progress.query?.start ? timestampNs(progress.query.start).toString() : '0';
    } catch {
      return '0';
    }
  });
  let id = $derived(page.params.id ?? '');
  const selectedCoverage = () =>
    selected.map((key) => metadata?.coverage?.[key]).filter((c) => c?.start_ns && c?.end_ns);
  function preset(common = false) {
    const coverage = selectedCoverage();
    if (!coverage.length) {
      error = 'No known time coverage for these channels.';
      return false;
    }
    const starts = coverage.map((c) => BigInt(c!.start_ns!)),
      ends = coverage.map((c) => BigInt(c!.end_ns!));
    const min = (a: bigint, b: bigint) => (a < b ? a : b),
      max = (a: bigint, b: bigint) => (a > b ? a : b);
    start = utc(starts.reduce(common ? max : min).toString());
    end = utc(ends.reduce(common ? min : max).toString());
    timestamp = start;
    return true;
  }
  function saveSelection(current = false) {
    const query = current ? request : progress.query;
    if (!query) return;
    try {
      writeExplorerPreferences(id, {
        selected,
        start: query.start,
        end: query.end,
        mode: query.mode,
        step_seconds: query.step_seconds,
        timestamp: query.timestamp
      });
    } catch {
      /* Queries remain available when browser storage is restricted. */
    }
  }
  function changeAnalysis(value: AppliedAnalysis) {
    appliedState = value;
    analysis = value.profile;
    selected = selected.filter((key) => metadata?.channels.some((channel) => channel.key === key));
    if (
      activeChannel &&
      !metadata?.channels.some((channel) => channel.key === activeChannel?.key)
    ) {
      activeChannel =
        metadata?.channels.find((channel) => channel.key === selected[0]) ??
        metadata?.channels[0] ??
        null;
    }
    if (analysis?.transformations?.length && !formulas.length)
      void loadFormulaLabels(controller.signal);
    requiresRun = true;
    inspected = null;
    queries.clear();
    profileNotice = `${value.profile?.name ?? 'Original archive policies'} selected. Run query to load observations.`;
    try {
      writeAppliedAnalysis(id, value);
    } catch {
      profileNotice += ' This browser could not retain the selection after navigation.';
    }
  }
  async function loadDetailedCoverage() {
    detailedController?.abort();
    const active = new AbortController();
    detailedController = active;
    detailedLoading = true;
    try {
      const detail = await api.metadata(id, active.signal);
      if (!active.signal.aborted) {
        archiveMetadata = detail;
        return detail;
      }
    } catch (e) {
      if (!active.signal.aborted) error = errorMessage(e);
    } finally {
      if (detailedController === active) detailedLoading = false;
    }
  }

  async function fullCoverage(common = false) {
    if (rangeLoading) return;
    rangeLoading = true;
    rangeNotice = 'Loading exact time bounds…';
    try {
      if (
        metadata?.metadata_detail === 'overview' &&
        metadata.coverage_status !== 'exact' &&
        !(await loadDetailedCoverage())
      ) {
        rangeNotice = 'Exact time bounds could not be loaded. The existing range was kept.';
        return;
      }
      if (!preset(common)) {
        rangeNotice = 'No exact time bounds are available. Choose a range manually.';
        return;
      }
      rangeNotice = selected.some((key) => virtualChannels.some((channel) => channel.key === key))
        ? 'Recipe output bounds use the source stream. Run query to apply the range.'
        : 'Exact channel time bounds selected. Run query to apply the range.';
    } finally {
      rangeLoading = false;
    }
  }

  function run() {
    if (controller.signal.aborted || loading || rangeLoading) return;
    if (!selected.length) {
      error = 'Select at least one channel.';
      return;
    }
    error = '';
    inspected = null;
    rangeNotice = '';
    profileNotice = '';
    requiresRun = false;
    if (appliedState) {
      appliedState = { ...appliedState, requires_run: false };
      try {
        writeAppliedAnalysis(id, appliedState);
      } catch {
        /* storage is optional */
      }
    }
    const query = { ...request, channels: [...selected] };
    // All panels share one evaluation instant even when latest requests are staggered.
    if (query.mode === 'latest' && !query.timestamp) query.timestamp = new Date().toISOString();
    queries.run(query);
    saveSelection();
  }
  function changeValueDisplay(showRaw: boolean) {
    native = showRaw;
    const displayed = progress.query;
    if (displayed?.mode === 'native') {
      inspected = null;
      queries.run({ ...displayed, display_values: showRaw ? 'raw' : 'processed' });
    }
  }
  function selectChannel(key: string, checked: boolean) {
    selected = checked ? [...selected, key] : selected.filter((channel) => channel !== key);
    if (inspected?.channel.key === key && !checked) inspected = null;
    if (!progress.query) {
      if (selected.length && !requiresRun) run();
      return;
    }
    queries.select(selected, displayBudget(plotWidth, selected.length));
    saveSelection();
  }
  async function load() {
    controller.abort();
    detailedController?.abort();
    queries.clear();
    controller = new AbortController();
    const signal = controller.signal;
    loading = true;
    manualSnapshot = null;
    error = '';
    try {
      const [overview, flags] = await Promise.all([
        api.metadata(id, signal, 'overview'),
        api.manualFlags(id, signal)
      ]);
      if (signal.aborted) return;
      archiveMetadata = overview;
      manualSnapshot = flags;
      appliedState = readAppliedAnalysis(id);
      formulas = [];
      formulaNotice = '';
      analysis = appliedState?.profile ?? null;
      profileNotice = '';
      if (analysis?.transformations?.length) void loadFormulaLabels(signal);
      if (
        analysis &&
        Object.keys(analysis.channels).some(
          (key) => !metadata!.channels.some((channel) => channel.key === key)
        )
      ) {
        analysis = null;
        appliedState = null;
        profileNotice =
          'The stored profile references channels outside this archive. Original archive policies are active.';
      }
      requiresRun = !!analysis || !!appliedState?.requires_run;
      selected = metadata!.channels
        .filter((c) => ['ctd.01.temperature', 'ctd.01.pressure'].includes(c.key))
        .map((c) => c.key);
      if (!selected.length)
        selected = metadata!.channels
          .filter((c) => !c.value_type.includes('array') && c.value_type !== 'text')
          .slice(0, 2)
          .map((c) => c.key);
      activeChannel =
        metadata!.channels.find((c) => c.key === selected[0]) ?? metadata!.channels[0];
      preset();
      const preview = initialRange(selectedCoverage());
      rangeNotice =
        overview.metadata_detail === 'overview' && overview.coverage_status !== 'exact'
          ? 'Initial preview uses estimated catalog time bounds. Full coverage loads exact channel bounds.'
          : '';
      if (preview) {
        start = utc(preview.start);
        end = utc(preview.end);
        timestamp = start;
        rangeNotice =
          'Showing the first minute for a quick preview using catalog time bounds. Choose Full coverage and Run query to explore the entire deployment.';
      }
      let restored = false;
      const saved = readExplorerPreferences(id);
      if (saved) {
        selected = saved.selected.filter((key) =>
          metadata!.channels.some((channel) => channel.key === key)
        );
        if (saved.start && saved.end) {
          start = saved.start;
          end = saved.end;
          timestamp = saved.timestamp ?? saved.start;
          restored = true;
        }
        if (saved.mode) mode = saved.mode;
        if (saved.step_seconds) step = saved.step_seconds;
        activeChannel =
          metadata!.channels.find((channel) => channel.key === selected[0]) ??
          metadata!.channels[0];
        if (restored) rangeNotice = 'Saved range restored. Run query to load observations.';
      }
      requiresRun = requiresRun || restored;
      if (
        !selectedCoverage().some(
          (coverage) =>
            coverage?.start_ns != null &&
            coverage.end_ns != null &&
            BigInt(coverage.start_ns) < BigInt(coverage.end_ns)
        )
      ) {
        requiresRun = true;
        error = '';
        rangeNotice =
          'No bounded time range is available from the catalog. Choose a range or Load detailed coverage before running a query.';
      }
      if (analysis || appliedState?.requires_run)
        profileNotice = `${analysis?.name ?? 'Original archive policies'} restored. Run query to load observations.`;
      loading = false;
      if (selected.length && !requiresRun) {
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
    const observer = new ResizeObserver(() => {
      if (plotArea) plotWidth = plotArea.clientWidth;
    });
    if (plotArea) observer.observe(plotArea);
    return () => {
      observer.disconnect();
      controller.abort();
      detailedController?.abort();
      queries.dispose();
    };
  });
</script>

<svelte:head
  ><title>{String(metadata?.archive.deployment_name ?? 'Archive')} · IAS Explorer</title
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
                      >{analysis?.channels[channel.key]?.display_name ??
                        (channel.key.startsWith(channel.instrument_key + '.')
                          ? channel.key.slice(channel.instrument_key.length + 1)
                          : channel.key)}</span
                    ><small
                      >{analysis?.channels[channel.key]?.output_units ??
                        channel.units ??
                        'units unknown'}
                      {channel.virtual
                        ? '· recipe output'
                        : channel.value_type.includes('array')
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
  <main class="exploration-main" bind:this={plotArea}>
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
    {#if metadata}<AnalysisProfilePicker
        archiveId={id}
        value={appliedState}
        onchange={changeAnalysis}
        onmanage={() => saveSelection(true)}
      />{/if}
    {#if profileNotice}<p class="notice" role="status">{profileNotice}</p>{/if}
    {#if formulaNotice}<p class="notice" role="status">{formulaNotice}</p>{/if}
    {#if virtualChannels.length}<button class="button" onclick={chooseComparison}
        >Select recipe inputs and outputs</button
      >{/if}
    {#if analysis}<p class="muted">
        Active analysis: <strong>{analysis.name}</strong>. Configure its processing on the archive
        settings page. Queries and exports use the complete applied snapshot.
      </p>{/if}
    {#if analysis && mode !== 'series' && selected.some((key) => analysis?.channels[key]?.aggregation)}<p
        class="notice warning"
      >
        This selection uses time-window aggregation. Choose Regular series in Query mode before
        running it.
      </p>{/if}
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
            disabled={rangeLoading}
            bind:value={start}
            placeholder="2026-01-02T00:00:00Z"
            required={mode === 'native' || mode === 'series'}
          /></label
        ><span class="range-arrow">→</span><label
          >End (UTC)<input
            disabled={rangeLoading}
            bind:value={end}
            placeholder="2026-01-02T00:00:12Z"
            required={mode === 'native' || mode === 'series'}
          /></label
        ><button
          type="button"
          class="preset"
          disabled={detailedLoading}
          onclick={() => fullCoverage()}
          >{rangeLoading ? 'Loading exact bounds…' : 'Full coverage'}</button
        ><button
          type="button"
          class="preset"
          disabled={detailedLoading}
          onclick={() => fullCoverage(true)}>Common range</button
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
          >{/if}<button
          class="button primary"
          disabled={loading || rangeLoading || !manualSnapshot || !selected.length}
          >Run query</button
        ><ExportControl
          archiveId={id}
          query={progress.query ?? request}
          label="Export displayed CSV"
          disabled={loading ||
            rangeLoading ||
            !manualSnapshot ||
            !progress.query ||
            querying ||
            !!progress.stale?.length ||
            !progress.series.length ||
            progress.series.length !== progress.query.channels.length}
        />
      </div>
    </form>
    <p class="muted">
      Sensor selections update plots automatically for the current query. Apply changed time ranges
      or modes with Run query. Export uses the displayed query and includes every row and quality
      flag.
    </p>
    {#if selected.length > 4}<p class="notice">
        Plot detail is shared across {selected.length} channels to keep Explorer responsive. Select fewer
        channels or zoom in for more detail; observation pages and CSV keep full resolution.
      </p>{/if}
    <div class="plot-toolbar" aria-label="Plot interaction tools">
      <div class="quality-controls">
        <button class="button" aria-pressed={!flagMode} onclick={() => (flagMode = false)}
          >Drag to zoom</button
        >
        <button class="button" aria-pressed={flagMode} onclick={() => (flagMode = true)}
          >Flag period</button
        >
        <button
          class="button"
          onclick={() => {
            flagSelection = undefined;
            manualOpen = true;
          }}>Manage period flags</button
        >
        {#if flagMode}<span class="muted"
            >Drag across a source plot, then choose target channels.</span
          >{/if}
      </div>
    </div>
    {#if manualOpen && metadata}<ManualFlagEditor
        archiveId={id}
        channels={archiveMetadata?.channels ?? []}
        coverage={metadata.coverage}
        displayed={selected.filter(
          (key) => !virtualChannels.some((channel) => channel.key === key)
        )}
        selection={flagSelection}
        queryStart={progress.query?.start}
        queryEnd={progress.query?.end}
        onchange={flagsChanged}
        onloaded={(snapshot) => (manualSnapshot = snapshot)}
        ondraft={(range) => (flagDraft = range)}
        onclose={() => {
          manualOpen = false;
          flagSelection = undefined;
        }}
      />{/if}
    {#if manualNotice}<p class="notice" role="status">{manualNotice}</p>{/if}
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
          ><input
            type="checkbox"
            checked={native}
            disabled={(progress.query?.mode ?? mode) !== 'native'}
            onchange={(event) => changeValueDisplay(event.currentTarget.checked)}
          /> Stored raw values</label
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
          .length} plots available. Completed plots appear as each channel arrives.
        <button type="button" class="button" onclick={() => queries.cancel()}>Cancel query</button>
      </p>{/if}
    {#if progress.cancelled}<p class="notice" role="status">
        Query cancelled. Previous plots remain available; choose Run query to prepare the current
        range.
      </p>{/if}
    {#each progress.pending as key (key)}<div
        class="notice"
        role="status"
        aria-label={`Loading ${key}`}
      >
        Preparing {key}… {(progress.work?.[key]?.processed_points ?? 0).toLocaleString()} output values
        prepared.{#if progress.work?.[key]?.processed_source_points != null}
          {progress.work[key].processed_source_points?.toLocaleString()} source observations read.{/if}{#if progress.work?.[key]?.phase}
          {progress.work[key].phase}.{/if}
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
    {#if native && progress.query && progress.query.mode !== 'native'}<div class="notice warning">
        Switch to Native observations to compare stored raw values.
      </div>{/if}
    {#if !selected.length}<div class="empty">
        <h3>Select a channel to begin</h3>
        <p>Use the instrument tree to add measurements to your query.</p>
      </div>{:else if result}{#each result.series as series (series.channel)}
        {#if progress.stale?.includes(series.channel)}<p class="notice" role="status">
            Previous plot for {series.channel}. The current range has not finished loading.
          </p>{/if}<TimeSeries
          {series}
          {originNs}
          native={series.rows[0]?.display_basis === 'stored_raw' ||
            (!series.rows[0]?.display_basis &&
              progress.query?.display_values === 'raw' &&
              !progress.query?.analysis?.transformations?.some(
                (step) => step.output === series.channel
              ))}
          {filter}
          {highlight}
          {flagMode}
          queryRange={progress.query ?? undefined}
          draftRange={manualOpen && flagDraft?.channels.includes(series.channel)
            ? flagDraft
            : undefined}
          oninspect={(row) => inspect(row, series.channel)}
          onrange={(left, right) => selectRange(left, right, series.channel)}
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
      {#if progress.query}<ObservationBrowser
          archiveId={id}
          query={progress.query}
          {filter}
          native={progress.query.display_values === 'raw'}
          oninspect={inspect}
        />{/if}{/if}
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
      <a
        class="button"
        href={`/archives/${encodeURIComponent(id)}/settings?channel=${encodeURIComponent(activeChannel.key)}`}
        onclick={() => saveSelection(true)}>Edit channel settings</a
      >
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
            {#if activeChannel.virtual}
              Time bounds come from the source stream. Output availability depends on recipe inputs.<br
              />
            {:else if metadata?.coverage?.[activeChannel.key]?.count == null}
              Exact channel counts not loaded.<br />
              <button class="button" disabled={detailedLoading} onclick={loadDetailedCoverage}
                >{detailedLoading ? 'Loading detailed coverage…' : 'Load detailed coverage'}</button
              ><br />
            {:else}
              {metadata.coverage[activeChannel.key].count} timed observations<br />{metadata
                .coverage[activeChannel.key].untimed_count ?? 'Unknown'} with unknown event time<br
              />
            {/if}<span class="mono"
              >{utc(metadata?.coverage?.[activeChannel.key]?.start_ns)}<br />{utc(
                metadata?.coverage?.[activeChannel.key]?.end_ns
              )}</span
            ><small
              >{metadata?.coverage?.[activeChannel.key]?.status === 'estimated' ||
              metadata?.coverage_status === 'estimated'
                ? 'Estimated channel bounds from catalog · '
                : ''}End exclusive · UTC</small
            >
          </dd>
        </div>
        <div>
          <dt>Calibration</dt>
          <dd>
            {#if activeChannel.virtual}
              {#each (analysis?.transformations ?? []).filter((step) => step.output === activeChannel?.key) as step (step.output)}
                {step.formula} · v{step.version}<br />{step.stage === 'transform'
                  ? 'Before filtering'
                  : 'After smoothing'}
              {/each}
            {:else}
              {activeChannel.calibration
                ? `${activeChannel.calibration.method} · ${activeChannel.calibration.revision}`
                : 'Unconfigured · native quantities'}
            {/if}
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
