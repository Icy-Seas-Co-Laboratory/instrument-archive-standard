<script lang="ts">
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import WorkspaceSetup from '$lib/components/WorkspaceSetup.svelte';
  import { api } from '$lib/api';
  import type { ArchiveSummary, Candidates } from '$lib/types';
  import { bytes, utc, errorMessage } from '$lib/format';
  let archives = $state<ArchiveSummary[]>([]),
    candidates = $state<Candidates | null>(null),
    loading = $state(true),
    error = $state(''),
    registering = $state(false),
    selected = $state(''),
    validating = $state<string[]>([]);
  async function load() {
    loading = true;
    error = '';
    try {
      [archives, candidates] = await Promise.all([api.archives(), api.candidates()]);
      selected = candidates.archives[0]?.path ?? '';
    } catch (e) {
      error = errorMessage(e);
    } finally {
      loading = false;
    }
  }
  async function register() {
    registering = true;
    error = '';
    try {
      await api.register(selected);
      await load();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      registering = false;
    }
  }
  async function validate(id: string) {
    if (validating.includes(id)) return;
    validating = [...validating, id];
    error = '';
    try {
      const refreshed = await api.validateArchive(id);
      archives = archives.map((archive) => (archive.id === id ? refreshed : archive));
    } catch (e) {
      error = errorMessage(e);
    } finally {
      validating = validating.filter((key) => key !== id);
    }
  }
  onMount(load);
</script>

<main class="page archive-home">
  <div class="eyebrow">WORKSPACE / ARCHIVE CATALOG</div>
  <div class="page-title">
    <div>
      <h1>Your observations, in context.</h1>
      <p>Discover deployments. Inspect observations. Keep the science traceable.</p>
    </div>
    <a class="button primary" href="/ingestion">＋ Build an archive</a>
  </div>
  <WorkspaceSetup onrefresh={load} oncreated={(archive) => goto(`/archives/${archive.id}`)} />
  <div class="stat-strip">
    <div>
      <span>REGISTERED ARCHIVES</span><strong>{archives.length.toString().padStart(2, '0')}</strong>
    </div>
    <div>
      <span>INSTRUMENTS</span><strong>{archives.reduce((n, a) => n + a.instrument_count, 0)}</strong
      >
    </div>
    <div>
      <span>SCIENTIFIC CHANNELS</span><strong
        >{archives.reduce((n, a) => n + a.channel_count, 0)}</strong
      >
    </div>
    <div>
      <span>ARCHIVE STORAGE</span><strong
        >{bytes(archives.reduce((n, a) => n + a.size_bytes, 0))}</strong
      >
    </div>
  </div>
  {#if error}<div class="notice error" role="alert">
      <strong>Unable to complete request</strong>
      <p>{error}</p>
      <button onclick={load}>Retry connection</button>
    </div>{/if}
  <section class="section">
    <div class="section-heading">
      <h2>Archive catalog <span class="count">{archives.length}</span></h2>
      <span class="muted">Local, registered deployments</span>
    </div>
    {#if loading}<div class="empty" role="status">
        Connecting to IAS…
      </div>{:else if !archives.length}<div class="empty">
        <span class="empty-icon">▤</span>
        <h3>No archives registered</h3>
        <p>Register a validated archive below, or build one from configured source files.</p>
      </div>{:else}<div class="archive-grid">
        {#each archives as archive (archive.id)}<article class="archive-card">
            <div class="card-heading">
              <span class="archive-icon">▤</span><span
                class:danger={!archive.validation.valid &&
                  archive.validation.status !== 'not_checked'}
                class="status-badge"
                >{archive.validation.status === 'not_checked'
                  ? 'Validation not current'
                  : archive.validation.valid
                    ? '✓ Validated'
                    : '! Invalid'}</span
              ><span class="version">IAS {archive.format_version}</span>
            </div>
            <h3>{archive.name}</h3>
            <p class="mono path">{archive.path}</p>
            <dl class="archive-meta">
              <div>
                <dt>DEPLOYMENT ID</dt>
                <dd class="mono">{archive.deployment_id}</dd>
              </div>
              <div>
                <dt>TIME COVERAGE / UTC</dt>
                <dd>
                  {utc(archive.start_ns)}<br /><span class="muted">to {utc(archive.end_ns)}</span>
                </dd>
              </div>
            </dl>
            <div class="card-stats">
              <span><strong>{archive.instrument_count}</strong> instruments</span><span
                ><strong>{archive.channel_count}</strong> channels</span
              ><span>{bytes(archive.size_bytes)}</span>
            </div>
            <button
              class="button"
              disabled={validating.includes(archive.id)}
              onclick={() => validate(archive.id)}
            >
              {validating.includes(archive.id) ? 'Validating archive…' : 'Revalidate archive'}
            </button>
            {#if validating.includes(archive.id)}<p class="notice" role="status">
                Full integrity validation can take several minutes for large archives. You can
                continue browsing.
              </p>{/if}
            {#each archive.validation.warnings ?? [] as warning, i (i)}<p class="notice warning">
                {warning}
              </p>{/each}{#each archive.validation.errors ?? [] as issue, i (i)}<p
                class="notice error"
              >
                {issue}
              </p>{/each}<a class="card-open" href={`/archives/${archive.id}`}
              >Open explorer <span>→</span></a
            >
            <a class="button" href={`/archives/${archive.id}/settings`}>Archive settings</a>
          </article>{/each}
      </div>{/if}
  </section>
  <section class="register-panel" id="existing-archive">
    <div>
      <div class="eyebrow">BRING YOUR OWN ARCHIVE</div>
      <h2>Register existing archive</h2>
      <p>
        Select an archive from your archives folder. IAS checks its integrity before adding it to
        your catalog. Large archives can take several minutes.
      </p>
    </div>
    <form
      onsubmit={(e) => {
        e.preventDefault();
        register();
      }}
    >
      <label for="existing">Existing archive</label><select
        id="existing"
        bind:value={selected}
        disabled={!candidates?.archives.length}
        ><option value="" disabled>Select an archive</option
        >{#each candidates?.archives ?? [] as candidate (candidate.path)}<option
            value={candidate.path}>{candidate.label}</option
          >{/each}</select
      ><button class="button" disabled={!selected || registering}
        >{registering ? 'Validating…' : 'Validate & register'}</button
      >{#if candidates && !candidates.archives.length}<small
          >No archives found. Create a demo archive or build one from source files.</small
        >{/if}{#if candidates?.truncated}<small
          >Discovery limit reached. Narrow the configured roots.</small
        >{/if}
      <small
        >Missing <code>instruments.toml</code>?
        <a class="text-button" href="/ingestion">Create a configuration from source files</a
        >.</small
      >
    </form>
  </section>
</main>
