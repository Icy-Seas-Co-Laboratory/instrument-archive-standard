<script lang="ts">
  import { untrack } from 'svelte';
  import { bytes } from '$lib/format';
  import { sourceTree, toggleSources, selectionState, type SourceFolder } from '$lib/source-tree';
  import type { Candidate } from '$lib/types';
  let {
    sources,
    selected = $bindable<string[]>([]),
    disabled = false,
    truncated = false,
    label = 'Source files',
    onchange
  }: {
    sources: Candidate[];
    selected?: string[];
    disabled?: boolean;
    truncated?: boolean;
    label?: string;
    onchange?: (paths: string[]) => void;
  } = $props();
  let tree = $derived(sourceTree(sources)),
    chosen = $derived(new Set(selected)),
    all = $derived(selectionState(tree.descendants, chosen));
  let expanded = $state<string[]>([]),
    initialized = $state(false),
    search = $state('');
  let normalized = $derived(search.trim().toLowerCase());
  $effect(() => {
    if (!initialized && tree.folders.length) {
      expanded = untrack(() => tree.folders.map((folder) => folder.path));
      initialized = true;
    }
  });
  const matches = (folder: SourceFolder) =>
    !normalized || folder.descendants.some((path) => path.toLowerCase().includes(normalized));
  function choose(paths: string[], checked: boolean) {
    selected = toggleSources(selected, paths, checked);
    onchange?.(selected);
  }
  function toggle(path: string) {
    expanded = expanded.includes(path)
      ? expanded.filter((item) => item !== path)
      : [...expanded, path];
  }
  function expandAll() {
    const paths: string[] = [];
    const collect = (folder: SourceFolder) => {
      for (const child of folder.folders) {
        paths.push(child.path);
        collect(child);
      }
    };
    collect(tree);
    expanded = paths;
  }
</script>

<section class="source-browser" aria-label={label}>
  <div class="source-browser-toolbar">
    <label class="check-label"
      ><input
        type="checkbox"
        aria-label="Select all files"
        checked={all.checked}
        indeterminate={all.partial}
        {disabled}
        onchange={(event) => choose(tree.descendants, event.currentTarget.checked)}
      />Select all files <span class="count">{all.count} / {sources.length}</span></label
    ><button
      type="button"
      class="text-button"
      disabled={disabled || !selected.length}
      onclick={() => {
        selected = [];
        onchange?.(selected);
      }}>Clear selection</button
    ><button type="button" class="text-button" onclick={expandAll}>Expand all</button><button
      type="button"
      class="text-button"
      onclick={() => (expanded = [])}>Collapse all</button
    >
  </div>
  <input
    class="source-filter"
    aria-label="Filter source files"
    placeholder="Find a folder or file…"
    bind:value={search}
  />
  {#if normalized}<p class="config-help source-search-note">
      Filtering changes visibility. Folder and Select all actions include all descendant files,
      including hidden matches.
    </p>{/if}
  <div class="source-tree" role="group" aria-label="Folders and files">
    {#each tree.folders.filter(matches) as folder (folder.path)}{@render renderFolder(
        folder
      )}{/each}
    {#each tree.files.filter((file) => !normalized || file.path
          .toLowerCase()
          .includes(normalized)) as file (file.path)}{@render renderFile(file)}{/each}
    {#if !sources.length}<p class="notice">
        No source files found in this source folder. Choose another folder or add your logs here.
      </p>{:else if normalized && !sources.some((file) => file.path
          .toLowerCase()
          .includes(normalized))}<p class="notice">No folders or files match this filter.</p>{/if}
  </div>
  {#if truncated}<p class="notice warning">
      Source discovery was limited. Select all applies to the files listed here; narrow the
      configured import root to discover more.
    </p>{/if}
</section>
{#snippet renderFolder(folder: SourceFolder)}
  {@const state = selectionState(folder.descendants, chosen)}
  {@const isOpen = expanded.includes(folder.path) || Boolean(normalized)}
  <div class="source-folder">
    <div class="source-folder-row">
      <button
        type="button"
        class="folder-toggle"
        aria-label={`${isOpen ? 'Collapse' : 'Expand'} folder ${folder.path}`}
        aria-expanded={isOpen}
        onclick={() => toggle(folder.path)}>{isOpen ? '▾' : '▸'}</button
      ><input
        type="checkbox"
        aria-label={`Select folder ${folder.path}`}
        checked={state.checked}
        indeterminate={state.partial}
        {disabled}
        onchange={(event) => choose(folder.descendants, event.currentTarget.checked)}
      /><button
        type="button"
        class="folder-name"
        onclick={() => toggle(folder.path)}
        title={folder.path}>▱ {folder.name}</button
      ><span class="folder-count"
        >{state.count ? `${state.count} / ` : ''}{folder.descendants.length} files</span
      >
    </div>
    {#if isOpen}<div class="source-folder-children">
        {#each folder.folders.filter(matches) as child (child.path)}{@render renderFolder(
            child
          )}{/each}{#each folder.files.filter((file) => !normalized || file.path
              .toLowerCase()
              .includes(normalized)) as file (file.path)}{@render renderFile(file)}{/each}
      </div>{/if}
  </div>
{/snippet}
{#snippet renderFile(file: Candidate)}
  <label class="source-file-row"
    ><input
      type="checkbox"
      aria-label={file.path}
      checked={chosen.has(file.path)}
      {disabled}
      onchange={(event) => choose([file.path], event.currentTarget.checked)}
    /><span class="source-file-name" title={file.path}>▤ {file.path.split('/').at(-1)}</span><span
      class="source-file-size">{file.size_bytes == null ? '' : bytes(file.size_bytes)}</span
    ></label
  >
{/snippet}
