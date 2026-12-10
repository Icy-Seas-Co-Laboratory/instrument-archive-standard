<script lang="ts">
  import { onDestroy } from 'svelte';
  import { api, waitForPoll } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import { isDesktop, saveDesktopExport } from '$lib/desktop';
  import type { ExportJob, QueryRequest } from '$lib/types';

  let {
    archiveId,
    query,
    label = 'Export CSV',
    disabled = false
  }: { archiveId: string; query: QueryRequest; label?: string; disabled?: boolean } = $props();
  let job = $state<ExportJob | null>(null);
  let working = $state(false);
  let error = $state('');
  let controller: AbortController | undefined;
  let cancelled = $state(false);
  let exportArchiveId = $state('');
  let saving = $state(false);
  let savedPath = $state('');
  let saveCancelled = $state(false);
  let manifestPath = $state('');
  let savingManifest = $state(false);
  let manifestCancelled = $state(false);
  const desktop = isDesktop();
  const phaseLabel = (phase?: string) =>
    ({
      warming_up: 'Initializing filter history',
      filtering: 'Filtering source history',
      evaluating: 'Evaluating requested times',
      interpolating: 'Interpolating requested times',
      aggregating: 'Aggregating time windows',
      flagging: 'Flagging outputs',
      writing: 'Writing CSV',
      preparing: 'Preparing output',
      queued: 'Waiting to start'
    })[phase ?? ''] ?? '';

  async function deliver(id: string, jobId: string) {
    if (desktop) {
      saving = true;
      saveCancelled = false;
      error = '';
      try {
        const path = await saveDesktopExport(id, jobId);
        if (path === null) saveCancelled = true;
        else savedPath = path;
      } finally {
        saving = false;
      }
    } else {
      const link = document.createElement('a');
      link.href = api.exportDownloadUrl(id, jobId);
      link.download = 'ias-export.csv';
      link.click();
    }
  }

  async function saveAgain() {
    if (!job) return;
    try {
      await deliver(exportArchiveId, job.job_id);
    } catch (e) {
      error = errorMessage(e);
    }
  }
  async function saveManifest() {
    if (!job) return;
    savingManifest = true;
    error = '';
    manifestCancelled = false;
    try {
      const path = await saveDesktopExport(exportArchiveId, job.job_id, true);
      if (path === null) manifestCancelled = true;
      else manifestPath = path;
    } catch (e) {
      error = errorMessage(e);
    } finally {
      savingManifest = false;
    }
  }

  async function cancel() {
    cancelled = true;
    controller?.abort();
    working = false;
    if (job) {
      try {
        job = await api.cancelExport(exportArchiveId, job.job_id);
      } catch (e) {
        error = errorMessage(e);
      }
    }
  }
  async function start() {
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const id = archiveId;
    exportArchiveId = id;
    cancelled = false;
    savedPath = '';
    saveCancelled = false;
    manifestPath = '';
    manifestCancelled = false;
    job = null;
    error = '';
    working = true;
    try {
      // Let creation finish even if cancellation occurs before its ID arrives,
      // then cancel that exact worker rather than leaving an orphaned export.
      let activeJob = await api.startExport(id, { ...query, channels: [...query.channels] });
      if (cancelled || signal.aborted) {
        await api.cancelExport(id, activeJob.job_id);
        return;
      }
      job = activeJob;
      while (activeJob.status === 'queued' || activeJob.status === 'running') {
        await waitForPoll(signal);
        activeJob = await api.exportStatus(id, activeJob.job_id, signal);
        if (signal.aborted) return;
        job = activeJob;
      }
      if (activeJob.status === 'failed')
        throw new Error(activeJob.error ?? 'The export could not be prepared.');
      if (activeJob.status === 'complete') {
        await deliver(id, activeJob.job_id);
      }
    } catch (e) {
      if (!signal.aborted) error = errorMessage(e);
    } finally {
      if (controller?.signal === signal) working = false;
    }
  }
  onDestroy(() => {
    if (working && !saving) void cancel();
  });
</script>

<div class="export-control">
  <button
    type="button"
    class="button export"
    disabled={disabled || working || saving || savingManifest}
    onclick={start}>↓ {label}</button
  >
  {#if savingManifest}<span role="status">Choose where to save the processing manifest.</span>
  {:else if saving}<span role="status"
      >Choose where to save the CSV. The app saves it directly to disk.</span
    >
  {:else if working}<button type="button" class="button" onclick={cancel}>Cancel export</button>
    <span role="status"
      >Preparing full-resolution CSV… {(job?.processed_points ?? 0).toLocaleString()} values written.
      {#if job?.processed_source_points != null}{job.processed_source_points.toLocaleString()} source
        observations read.{/if}
      {#if phaseLabel(job?.phase)}{phaseLabel(job?.phase)}.{/if}</span
    >
  {:else if job?.status === 'complete'}
    {#if desktop}<button type="button" class="button" onclick={saveAgain}>Save CSV again</button>
      {#if savedPath}<span role="status" class="saved-path">Saved CSV to {savedPath}</span>{/if}
      {#if saveCancelled}<span role="status"
          >Save cancelled. The prepared export is still available.</span
        >{/if}
    {:else}<a href={api.exportDownloadUrl(exportArchiveId, job.job_id)} download="ias-export.csv"
        >Download CSV again</a
      >{/if}
    {#if job.manifest_url}
      {#if desktop}<button
          type="button"
          class="button"
          disabled={savingManifest}
          onclick={saveManifest}>Save processing manifest</button
        >
        {#if manifestPath}<span role="status" class="saved-path"
            >Saved processing manifest to {manifestPath}</span
          >{/if}
        {#if manifestCancelled}<span role="status"
            >Manifest save cancelled. The prepared manifest is still available.</span
          >{/if}
      {:else}<a href={job.manifest_url} download="ias-processing-manifest.json"
          >Download processing manifest</a
        >{/if}
    {/if}
  {:else if cancelled}<span role="status">Export cancelled.</span>{/if}
  {#if error}<span role="alert" class="notice error">{error}</span>{/if}
</div>

<style>
  .export-control {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .export-control span {
    font-size: 12px;
  }
  .saved-path {
    overflow-wrap: anywhere;
    min-width: 0;
  }
</style>
