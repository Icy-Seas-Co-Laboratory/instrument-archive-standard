<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import type { ArchiveSummary, Workspace } from '$lib/types';

  let {
    onrefresh,
    oncreated
  }: {
    onrefresh: () => void | Promise<void>;
    oncreated: (archive: ArchiveSummary) => void | Promise<void>;
  } = $props();
  let workspace = $state<Workspace | null>(null);
  let busy = $state('');
  let error = $state('');

  onMount(() => {
    let closed = false;
    // Workspace controls are optional when connecting to an older API.
    const refresh = () => {
      void api
        .workspace()
        .then((value) => {
          if (!closed) workspace = value;
        })
        .catch(() => {});
    };
    refresh();
    const timer = setInterval(() => {
      if (workspace && !workspace.can_change_roots && !busy) refresh();
    }, 5000);
    return () => {
      closed = true;
      clearInterval(timer);
    };
  });

  async function chooseArchivesFolder() {
    busy = 'archives';
    error = '';
    try {
      const previous = workspace?.archive_root;
      workspace = await api.chooseWorkspaceFolder('archives');
      if (workspace.archive_root !== previous) await onrefresh();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = '';
    }
  }

  async function sample() {
    busy = 'demo';
    error = '';
    try {
      await oncreated(await api.createDemo());
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = '';
    }
  }
</script>

<section class="workspace-setup" aria-labelledby="workspace-title">
  <div class="workspace-intro">
    <div>
      <h2 id="workspace-title">Start here</h2>
      <p>Open an existing TAS archive, build one from your logs, or try the sample data.</p>
    </div>
    <a class="text-button" href="/help">How to use Explorer →</a>
  </div>
  <div class="workspace-actions">
    <a class="button" href="#existing-archive">Open an existing archive</a>
    <a class="button" href="/ingestion">Build from source logs</a>
    {#if workspace}<button class="button" disabled={!!busy} onclick={sample}
        >{busy === 'demo' ? 'Preparing sample data…' : 'Try sample data'}</button
      >{/if}
  </div>
  {#if workspace}
    <section class="workspace-folders" aria-labelledby="archives-location-title">
      <h3 id="archives-location-title">Archives location</h3>
      <p>Existing archives are opened from this folder, and new archives are saved here.</p>
      <div class="archive-location">
        <span class="mono archive-path">{workspace.archive_root}</span>
        {#if workspace.can_choose_folders}<button
            class="button"
            disabled={!!busy || !workspace.can_change_roots}
            onclick={chooseArchivesFolder}
            >{busy === 'archives' ? 'Choosing folder…' : 'Choose archives folder'}</button
          >{/if}
      </div>
      {#if workspace.can_choose_folders}
        <p>Changing the archives location refreshes the catalog; it does not move your files.</p>
        {#if !workspace.can_change_roots}<p class="notice" role="status">
            Folder changes are unavailable while an import is active. Wait for it to finish.
          </p>{/if}
      {:else}<p>Archive folder selection is available in the desktop app or local launcher.</p>{/if}
    </section>
  {/if}
  {#if busy === 'archives'}<p class="notice" role="status">
      Choose an archives folder in the window on your computer, or cancel to keep the current
      location.
    </p>{/if}
  {#if error}<div class="notice error" role="alert"><p>{error}</p></div>{/if}
</section>

<style>
  .workspace-setup {
    background: white;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 24px;
    margin-bottom: 26px;
  }
  .workspace-intro,
  .workspace-actions {
    display: flex;
    gap: 14px;
    flex-wrap: wrap;
    align-items: center;
  }
  .workspace-intro {
    justify-content: space-between;
  }
  .workspace-intro p {
    margin-top: 8px;
  }
  .workspace-actions {
    margin-top: 18px;
  }
  .workspace-folders {
    border-top: 1px solid var(--border);
    margin-top: 22px;
    padding-top: 18px;
  }
  .workspace-folders h3 {
    font-size: 1rem;
    margin: 0;
  }
  .workspace-folders p {
    margin-top: 12px;
    color: #5e7482;
  }
  .archive-location {
    display: flex;
    align-items: center;
    gap: 1rem;
    margin: 1rem 0;
  }
  .archive-path {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  @media (max-width: 700px) {
    .workspace-setup {
      padding: 18px;
    }
    .archive-location {
      flex-direction: column;
      align-items: stretch;
      gap: 8px;
    }
    .workspace-actions > * {
      width: 100%;
    }
  }
</style>
