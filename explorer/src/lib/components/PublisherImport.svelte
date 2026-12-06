<script lang="ts">
  import { api } from '$lib/api';
  import LogTypeTabs from './LogTypeTabs.svelte';
  import { errorMessage } from '$lib/format';
  import type { Candidate, PublisherPreflight } from '$lib/types';

  let {
    sources,
    sourceRoot,
    onstarted
  }: { sources: Candidate[]; sourceRoot?: string; onstarted: () => Promise<void> } = $props();
  let report = $state<PublisherPreflight | null>(null);
  let activePublisher = $state('overview'),
    publisherPage = $state(0),
    diagnosticsOpen = $state(false);
  let publisherNames = $derived([
    ...new Set(report?.files.map((file) => String(file.publisher_name ?? 'Ancillary files')) ?? [])
  ]);
  let publisherTabs = $derived([
    { id: 'overview', label: 'Overview', detail: `${report?.files.length ?? 0} files` },
    ...publisherNames.map((name) => {
      const files = report!.files.filter(
        (file) => String(file.publisher_name ?? 'Ancillary files') === name
      );
      return {
        id: name,
        label: name,
        detail: `${files.length} files`,
        attention: files.some((file) => Array.isArray(file.errors) && file.errors.length > 0)
      };
    })
  ]);
  let publisherFiles = $derived(
    report?.files.filter(
      (file) => String(file.publisher_name ?? 'Ancillary files') === activePublisher
    ) ?? []
  );
  $effect(() => {
    if (activePublisher) publisherPage = 0;
  });
  function count(file: Record<string, unknown>, key: string) {
    const value = (file.counts as Record<string, unknown> | undefined)?.[key];
    return typeof value === 'number' ? value.toLocaleString() : '—';
  }
  let path = $state('');
  let name = $state('');
  let reference = $state<'unresolved' | 'labview-system'>('unresolved');
  let busy = $state(false);
  let scanning = $state(false);
  let error = $state('');
  let directories = $derived(
    [
      ...new Set(
        sources.flatMap((source) => {
          const parts = source.path.split('/');
          return parts.slice(0, -1).map((_, index) => parts.slice(0, index + 1).join('/'));
        })
      )
    ].sort()
  );

  function invalidate() {
    report = null;
    activePublisher = 'overview';
    publisherPage = 0;
    error = '';
  }
  async function scan() {
    error = '';
    report = null;
    scanning = true;
    try {
      report = await api.publisherPreflight(path.trim() || '.', reference);
    } catch (issue) {
      error = errorMessage(issue);
    } finally {
      scanning = false;
    }
  }
  async function build() {
    if (!report?.ready) return;
    error = '';
    busy = true;
    try {
      await api.importPublishers(name, report.id);
      name = '';
      await onstarted();
    } catch (issue) {
      error = errorMessage(issue);
    } finally {
      busy = false;
    }
  }
</script>

<details class="form-card publisher-import">
  <summary><strong>Import publisher logs</strong></summary>
  <p class="muted">
    Scan a complete publisher folder, review its schemas and clock interpretation, then build a
    compact archive with source reconciliation.
  </p>
  <form
    onsubmit={(event) => {
      event.preventDefault();
      scan();
    }}
  >
    <label
      >Publisher directory
      <input
        list="publisher-directories"
        bind:value={path}
        oninput={invalidate}
        placeholder="Selected source folder, or a subfolder"
        disabled={scanning || busy}
      />
      <datalist id="publisher-directories"
        >{#each directories as directory (directory)}<option value={directory}
          ></option>{/each}</datalist
      >
    </label>
    <p class="muted">
      Leave Publisher directory blank to scan the selected source folder{sourceRoot
        ? `: ${sourceRoot}`
        : ''}.
    </p>
    <label
      >Recorded clock interpretation
      <select bind:value={reference} onchange={invalidate} disabled={scanning || busy}>
        <option value="unresolved"
          >Unknown — retain native time without a normalized timestamp</option
        >
        <option value="labview-system">LabVIEW system clock — convert the 1904 epoch</option>
      </select>
    </label>
    <p class="notice">
      System-clock normalization does not synchronize the computer with GPS. No GPS correction will
      be applied.
    </p>
    <button class="button" disabled={scanning || busy}
      >{scanning ? 'Checking every source row…' : 'Preflight publisher directory'}</button
    >
  </form>
  {#if scanning}<p role="status">
      Reading every telemetry row and hashing the originals. Large deployments can take several
      minutes.
    </p>{/if}
  {#if error}<p class="notice error" role="alert">{error}</p>{/if}
  {#if report}
    <p class="notice" class:error={!report.ready} role="status">
      <strong>{report.ready ? 'Preflight ready' : 'Preflight blocked'}</strong>
      · {report.totals.files?.toLocaleString() ?? 0} files · {report.totals.records?.toLocaleString() ??
        0} acquisition records
    </p>
    <p>
      {report.totals.parsed_records?.toLocaleString() ?? 0} parsed · {report.totals.rejected_records?.toLocaleString() ??
        0} retained rejected · {report.totals.untimed_records?.toLocaleString() ?? 0} untimed · {report.totals.ancillary_files?.toLocaleString() ??
        0} ancillary files retained
    </p>
    {#each report.errors.slice(0, 10) as issue, index (index)}<p class="notice error">
        {issue}
      </p>{/each}
    {#each report.warnings.slice(0, 5) as warning, index (index)}<p class="notice warning">
        {warning}
      </p>{/each}
    <LogTypeTabs
      id="publisher-log-types"
      label="Publisher log types"
      note="All log types remain included in the archive build"
      items={publisherTabs}
      bind:value={activePublisher}
    >
      {#if activePublisher === 'overview'}
        <p>
          Open a publisher tab to inspect its source files and parser profiles. Every log type is
          included in preflight and the archive build, regardless of the open tab.
        </p>
        <p class="muted">
          Clock interpretation is shared for this deployment. Per-file schema evidence and rejected
          rows are retained.
        </p>
      {:else}
        <h3>{activePublisher}</h3>
        <p class="muted">
          {publisherFiles.length} source files · original file identities and parser evidence
        </p>
        <div class="publisher-files">
          {#each publisherFiles.slice(publisherPage * 50, (publisherPage + 1) * 50) as file, index (`${activePublisher}:${publisherPage}:${index}`)}
            <details class="publisher-file">
              <summary
                ><span>{String(file.path)}</span><small
                  >{count(file, 'records')} records · {String(
                    file.classification ?? 'source'
                  )}</small
                ></summary
              >
              <p>
                Parser profile: <code>{String(file.profile_id ?? 'No telemetry profile')}</code>
              </p>
              <p>
                {count(file, 'parsed_records')} parsed · {count(file, 'rejected_records')} rejected ·
                {count(file, 'untimed_records')} untimed
              </p>
              {#if Array.isArray(file.errors)}{#each file.errors as issue, i (i)}<p
                    class="notice error"
                  >
                    {String(issue)}
                  </p>{/each}{/if}
              {#if Array.isArray(file.warnings)}{#each file.warnings as issue, i (i)}<p
                    class="notice warning"
                  >
                    {String(issue)}
                  </p>{/each}{/if}
            </details>
          {/each}
        </div>
        {#if publisherFiles.length > 50}<div
            class="publisher-pages"
            aria-label="Publisher source pages"
          >
            <button
              class="button"
              disabled={publisherPage === 0}
              onclick={() => (publisherPage -= 1)}>Previous files</button
            ><span
              >{publisherPage * 50 + 1}–{Math.min((publisherPage + 1) * 50, publisherFiles.length)} of
              {publisherFiles.length}</span
            ><button
              class="button"
              disabled={(publisherPage + 1) * 50 >= publisherFiles.length}
              onclick={() => (publisherPage += 1)}>Next files</button
            >
          </div>{/if}
      {/if}
    </LogTypeTabs>
    <details bind:open={diagnosticsOpen}>
      <summary>Source profiles and diagnostics · complete report JSON</summary>
      {#if diagnosticsOpen}<pre>{JSON.stringify(report, null, 2)}</pre>{/if}
    </details>
    {#if report.ready}
      <form
        onsubmit={(event) => {
          event.preventDefault();
          build();
        }}
      >
        <label
          >Publisher archive name<input
            bind:value={name}
            pattern="[A-Za-z0-9][A-Za-z0-9_-]*"
            maxlength="80"
            required
            disabled={busy}
          /></label
        >
        <button class="button primary" disabled={busy || !name}
          >{busy ? 'Submitting…' : 'Build verified publisher archive'}</button
        >
      </form>
    {/if}
  {/if}
</details>

<style>
  p {
    overflow-wrap: anywhere;
  }
  .publisher-files {
    max-height: 28rem;
    overflow-y: auto;
  }
  .publisher-file {
    border-bottom: 1px solid var(--border);
    padding: 0.65rem 0;
  }
  .publisher-file summary span,
  .publisher-file summary small {
    display: block;
    overflow-wrap: anywhere;
  }
  .publisher-file summary small {
    color: #607887;
    margin-top: 0.3rem;
    font-weight: normal;
  }
  .publisher-file code {
    overflow-wrap: anywhere;
  }
  .publisher-pages {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.75rem;
    margin: 0.75rem 0;
  }
</style>
