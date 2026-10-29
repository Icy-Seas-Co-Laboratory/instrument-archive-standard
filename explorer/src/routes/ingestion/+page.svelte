<script lang="ts">
  import SourceBrowser from '$lib/components/SourceBrowser.svelte';
  import ConfigurationBuilder from '$lib/components/ConfigurationBuilder.svelte';
  import { onMount } from 'svelte';
  import { api } from '$lib/api';
  import { errorMessage, bytes } from '$lib/format';
  import type { Candidates, ImportJob, SourceMapping } from '$lib/types';
  let candidates = $state<Candidates | null>(null),
    jobs = $state<ImportJob[]>([]),
    name = $state(''),
    config = $state(''),
    sources = $state<SourceMapping[]>([{ path: '', stream: '' }]),
    setupOpen = $state(false),
    bulkStream = $state(''),
    error = $state(''),
    submitting = $state(false),
    loading = $state(true);
  let smallMappingSet = $derived(sources.length <= 3);
  let mappingsOpen = $derived(smallMappingSet);
  let streams = $derived(candidates?.configs.find((c) => c.path === config)?.streams ?? []);
  let selectedInputs = $derived(
    sources.filter((source) => source.path).map((source) => source.path)
  );
  let mappingGroups = $derived(
    [...new Set(sources.filter((source) => source.path).map((source) => source.stream))].map(
      (stream) => ({
        stream,
        count: sources.filter((source) => source.path && source.stream === stream).length
      })
    )
  );
  function selectInputs(paths: string[]) {
    const previous = new Map(sources.map((source) => [source.path, source]));
    sources = paths.map(
      (path) =>
        previous.get(path) ?? {
          path,
          stream: bulkStream || (streams.length === 1 ? streams[0].key : '')
        }
    );
  }
  async function refresh() {
    try {
      jobs = await api.jobs();
    } catch (e) {
      error = errorMessage(e);
    }
  }
  async function load() {
    try {
      [candidates, jobs] = await Promise.all([api.candidates(), api.jobs()]);
      config = candidates.configs[0]?.path ?? '';
    } catch (e) {
      error = errorMessage(e);
    } finally {
      loading = false;
    }
  }
  async function created(candidate: import('$lib/types').Candidate, mappings: SourceMapping[]) {
    candidates = await api.candidates();
    config = candidate.path;
    sources = mappings;
  }
  async function submit() {
    error = '';
    submitting = true;
    try {
      await api.import({ name, config, sources });
      name = '';
      await refresh();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      submitting = false;
    }
  }
  onMount(() => {
    load();
    const interval = setInterval(() => {
      if (jobs.some((j) => ['queued', 'running'].includes(j.status))) refresh();
    }, 1000);
    return () => clearInterval(interval);
  });
</script>

<main class="page ingestion-page">
  <div class="eyebrow">WORKSPACE / HISTORICAL INGESTION</div>
  <div class="page-title">
    <div>
      <h1>From source to science.</h1>
      <p>Build an archive using TAS parsers, calibration, and immutable provenance.</p>
    </div>
    <a class="button" href="/">← Archive catalog</a>
  </div>
  {#if error}<div class="notice error" role="alert">{error}</div>{/if}{#if loading}<div
      class="empty"
      role="status"
    >
      Reading configured import sources…
    </div>{/if}
  {#if candidates}<ConfigurationBuilder
      bind:open={setupOpen}
      sources={candidates.sources}
      truncated={candidates.truncated}
      missing={!candidates.configs.length}
      oncreated={created}
    />{/if}
  <div class="ingestion-grid">
    <section class="form-card">
      <div class="section-heading">
        <h2>Build archive from source files</h2>
        <span class="step-number">01</span>
      </div>
      <p class="muted">
        Files remain on the server. Select a configuration and map each source to its declared
        record stream.
      </p>
      <form
        onsubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <label
          >Archive name<input
            bind:value={name}
            placeholder="e.g. arctic-survey-03"
            pattern="[A-Za-z0-9][A-Za-z0-9_-]*"
            title="Letters, digits, underscores and hyphens"
            required
            maxlength="80"
          /></label
        ><label
          >Instrument configuration<select bind:value={config} required
            ><option value="" disabled>Select instruments.toml</option
            >{#each candidates?.configs ?? [] as candidate (candidate.path)}<option
                value={candidate.path}>{candidate.label}</option
              >{/each}</select
          ></label
        >
        <h3>Input sources</h3>
        {#if config && !setupOpen}<SourceBrowser
            sources={candidates?.sources ?? []}
            selected={selectedInputs}
            truncated={candidates?.truncated ?? false}
            onchange={selectInputs}
            disabled={submitting}
            label="Import source files"
          />
          <div class="bulk-time">
            <label
              >Map selected files to stream<select bind:value={bulkStream}
                ><option value="">Choose a configured stream</option
                >{#each streams as stream (stream.key)}<option value={stream.key}
                    >{stream.key}</option
                  >{/each}</select
              ></label
            ><button
              type="button"
              class="button"
              disabled={!bulkStream || !selectedInputs.length}
              onclick={() =>
                (sources = sources.map((source) => ({ ...source, stream: bulkStream })))}
              >Apply stream</button
            >
          </div>{/if}
        {#if selectedInputs.length}<div class="notice">
            <strong>{selectedInputs.length} files selected</strong
            >{#each mappingGroups as group (group.stream)}<p>
                {group.stream || 'Stream selection needed'} · {group.count} files
              </p>{/each}
          </div>{/if}
        <details class="individual-mappings" bind:open={mappingsOpen}>
          <summary>Review or edit individual source mappings</summary>
          {#if mappingsOpen}
            {#if sources.length > 20}<p class="config-help">
                Showing the first 20 mappings. Use folder selection and Apply stream for bulk
                changes across all {sources.length} files.
              </p>{/if}
            <div class="section-heading">
              <h3>Individual source mappings</h3>
              <button
                type="button"
                class="text-button"
                disabled={sources.length >= 20}
                onclick={() => (sources = [...sources, { path: '', stream: '' }])}
                >＋ Add source</button
              >
            </div>
            {#each sources.slice(0, 20) as source, i (i)}<div class="source-row">
                <label
                  >Source file {i + 1}<select bind:value={source.path} required
                    ><option value="" disabled>Select source</option
                    >{#each candidates?.sources ?? [] as candidate (candidate.path)}<option
                        value={candidate.path}
                        >{candidate.label} ({bytes(candidate.size_bytes ?? 0)})</option
                      >{/each}</select
                  ></label
                ><label
                  >Record stream {i + 1}<select bind:value={source.stream} required
                    ><option value="" disabled>Select stream</option
                    >{#each streams as stream (stream.key)}<option value={stream.key}
                        >{stream.key}</option
                      >{/each}</select
                  ></label
                >{#if sources.length > 1}<button
                    type="button"
                    class="icon-button"
                    aria-label={`Remove source ${i + 1}`}
                    onclick={() => (sources = sources.filter((_, n) => n !== i))}>×</button
                  >{/if}
              </div>{/each}
          {/if}
        </details>
        <div class="notice">
          <strong>One scientific pipeline</strong>
          <p>
            TAS processes the original files in a background job, seals the archive, and validates
            it before registration. You can leave this page while the job runs.
          </p>
        </div>
        <button
          class="button primary full"
          disabled={submitting ||
            !config ||
            !sources.length ||
            sources.some((source) => !source.path || !source.stream)}
          >{submitting ? 'Submitting…' : 'Start import job'}</button
        >
      </form>
    </section>
    <section class="jobs-panel">
      <div class="section-heading">
        <h2>Import activity <span class="count">{jobs.length}</span></h2>
        <button class="text-button" onclick={refresh}>Refresh ↻</button>
      </div>
      {#if !jobs.length}<div class="empty">
          <span class="empty-icon">⇥</span>
          <h3>No import jobs yet</h3>
          <p>New jobs and their persisted results appear here.</p>
        </div>{/if}{#each jobs as job (job.id)}<article class="job-card">
          <div class="section-heading">
            <h3>{job.name}</h3>
            <span class="status-badge" class:danger={['failed', 'interrupted'].includes(job.status)}
              >{job.status}</span
            >
          </div>
          <p class="mono muted">{job.id}</p>
          <progress
            value={job.completed_sources}
            max={Math.max(job.total_sources, 1)}
            aria-label={`Import progress ${job.name}`}
          ></progress>
          <div class="section-heading">
            <span>{job.completed_sources} / {job.total_sources} sources</span><strong
              >{job.record_count.toLocaleString()} records imported</strong
            >
          </div>
          {#each job.warnings as warning, i (i)}<p class="notice warning">
              {warning}
            </p>{/each}{#each job.errors as issue, i (i)}<p class="notice error" role="alert">
              {issue}
            </p>{/each}{#if job.validation}<p class="notice" class:error={!job.validation.valid}>
              {job.validation.valid ? '✓ Archive validation passed' : '! Archive validation failed'}
            </p>
            {#each job.validation.warnings ?? [] as warning, i (i)}<p class="notice warning">
                {warning}
              </p>{/each}{#each job.validation.errors ?? [] as issue, i (i)}<p class="notice error">
                {issue}
              </p>{/each}{/if}
          <details>
            <summary>Source details and diagnostics</summary>
            <pre>{JSON.stringify(job.sources, null, 2)}</pre>
          </details>
          {#if job.archive_id}<a class="card-open" href={`/archives/${job.archive_id}`}
              >Open explorer <span>→</span></a
            >{/if}
        </article>{/each}
    </section>
  </div>
</main>
