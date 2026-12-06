<script lang="ts">
  import type { Workspace } from '$lib/types';
  let {
    workspace,
    busy = false,
    onchoose
  }: { workspace: Workspace; busy?: boolean; onchoose: () => void } = $props();
</script>

<section class="source-location" aria-label="Source logs location">
  <div class="heading">
    <div>
      <div class="eyebrow">INPUT LOCATION</div>
      <h2>Source logs folder</h2>
    </div>
    {#if workspace.can_choose_folders}<button
        class="button"
        disabled={busy || !workspace.can_change_roots}
        onclick={onchoose}>{busy ? 'Choosing folder…' : 'Choose source logs folder…'}</button
      >{/if}
  </div>
  <p class="path">{workspace.import_root}</p>
  {#if workspace.can_choose_folders}<p>
      Choose a folder on this computer, including an external drive. Select files or subfolders
      below; originals stay in place. A different folder starts a new source selection; cancel keeps
      the draft.
    </p>
    {#if !workspace.can_change_roots}<p class="notice" role="status">
        Finish the active import before changing source folders.
      </p>{/if}
  {:else}<p>
      This connection uses a fixed source folder. Open the desktop app or local launcher to choose
      another folder on your computer.
    </p>{/if}
  {#if busy}<p class="notice" role="status">
      Choose a folder in the window on your computer. Cancel keeps the current folder and
      selections.
    </p>{/if}
</section>

<style>
  .source-location {
    background: white;
    border: 1px solid var(--border);
    border-top: 3px solid #147d91;
    border-radius: 7px;
    padding: 1.2rem 1.4rem;
    margin-bottom: 1.3rem;
  }
  .heading {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.8rem;
  }
  h2 {
    font-size: 1.1rem;
    margin: 0.3rem 0;
  }
  p {
    font-size: 0.86rem;
    color: #526d7b;
    margin: 0.7rem 0 0;
  }
  .path {
    font-family: ui-monospace, monospace;
    color: #244654;
    overflow-wrap: anywhere;
    background: #f1f6f8;
    border-radius: 5px;
    padding: 0.7rem;
  }
  @media (max-width: 600px) {
    .source-location {
      padding: 1rem;
    }
  }
</style>
