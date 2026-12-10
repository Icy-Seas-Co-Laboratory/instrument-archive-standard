<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { api } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import AnalysisSettings from '$lib/components/AnalysisSettings.svelte';
  import { logTypeLabel } from '$lib/log-types';
  import {
    readAppliedAnalysis,
    readExplorerPreferences,
    writeAppliedAnalysis,
    type AppliedAnalysis
  } from '$lib/archive-preferences';
  import type { AnalysisProfile, AnalysisProfileRevision, Metadata } from '$lib/types';
  let id = $derived(page.params.id ?? '');
  let metadata = $state<Metadata | null>(null),
    loading = $state(true),
    error = $state('');
  let active = $state(''),
    activeSource = $state(''),
    search = $state('');
  let requestedOutput = $state<string>();
  let expandedSources = $state<Record<string, boolean>>({});
  let applied = $state<AppliedAnalysis | null>(null);
  let groups = $derived(
    [...new Set(metadata?.channels.map((item) => item.stream_key) ?? [])].map((key) => {
      const channels = metadata!.channels.filter((item) => item.stream_key === key);
      return { key, label: logTypeLabel(channels[0].instrument_key), channels };
    })
  );
  let visibleGroups = $derived(
    groups
      .map((group) => ({
        ...group,
        channels: group.channels.filter((item) =>
          `${group.label} ${group.key} ${item.key} ${item.standard_name ?? ''}`
            .toLowerCase()
            .includes(search.toLowerCase())
        )
      }))
      .filter((group) => group.channels.length)
  );
  let source = $derived(groups.find((group) => group.key === activeSource));
  let channel = $derived(metadata?.channels.find((item) => item.key === active) ?? null);
  function chooseSource(key: string) {
    requestedOutput = undefined;
    activeSource = key;
    active = '';
    expandedSources[key] = true;
  }
  function chooseChannel(key: string, parent: string) {
    requestedOutput = undefined;
    activeSource = parent;
    active = key;
    expandedSources[parent] = true;
  }
  let controller: AbortController | undefined;
  async function load() {
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    loading = true;
    error = '';
    try {
      const result = await api.metadata(id, signal, 'overview');
      if (signal.aborted) return;
      metadata = result;
      applied = readAppliedAnalysis(id);
      const saved = readExplorerPreferences(id);
      const requested = page.url.searchParams.get('channel');
      const requestedChannel = result.channels.find((item) => item.key === requested);
      requestedOutput = requestedChannel ? undefined : (requested ?? undefined);
      active = requestedChannel?.key ?? '';
      activeSource =
        requestedChannel?.stream_key ??
        result.channels.find((item) => saved?.selected.includes(item.key))?.stream_key ??
        result.channels[0]?.stream_key ??
        '';
      expandedSources[activeSource] = true;
    } catch (e) {
      if (!signal.aborted) error = errorMessage(e);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }
  async function apply(profile: AnalysisProfile | null, saved?: AnalysisProfileRevision) {
    writeAppliedAnalysis(id, {
      schema_version: 1,
      profile,
      ...(saved ? { saved_id: saved.id, saved_revision: saved.revision } : {}),
      requires_run: true
    });
    await goto(`/archives/${encodeURIComponent(id)}`);
  }
  onMount(() => {
    void load();
    return () => controller?.abort();
  });
</script>

<svelte:head
  ><title>Archive settings · {String(metadata?.archive.deployment_name ?? 'IAS Explorer')}</title
  ></svelte:head
>
<main class="page settings-page">
  <div class="page-title">
    <div>
      <div class="eyebrow">ARCHIVE / REUSABLE ANALYSIS</div>
      <h1>Archive settings</h1>
      <p>{String(metadata?.archive.deployment_name ?? 'Loading archive…')}</p>
    </div>
    <a class="button" href={`/archives/${encodeURIComponent(id)}`}>Back to Explorer</a>
  </div>
  <p class="notice">
    Select a source to edit its shared filtering and interpolation, or select a child channel for
    its individual settings and flagging. Save and use in Explorer stores a profile revision before
    returning. Preview without saving uses a temporary draft. Query controls stay in Explorer.
  </p>
  {#if error}<p class="notice error" role="alert">
      {error}<button class="button" onclick={load}>Reload archive settings</button>
    </p>{/if}
  {#if loading}<p role="status">Opening archive metadata…</p>{:else if metadata}
    <div class="settings-layout">
      <nav class="channel-picker" aria-label="Archive sources and channels">
        <h2>Sources &amp; channels</h2>
        <label
          >Find source or channel<input
            aria-label="Find settings channel"
            bind:value={search}
            placeholder="Source, channel, or scientific term"
          /></label
        >
        <ul class="source-hierarchy">
          {#each visibleGroups as group (group.key)}<li>
              <div class="source-heading">
                <button
                  class="disclosure"
                  aria-label={`Toggle channels ${group.key}`}
                  aria-expanded={!!expandedSources[group.key] || !!search}
                  onclick={() => (expandedSources[group.key] = !expandedSources[group.key])}
                  >{expandedSources[group.key] || search ? '▾' : '▸'}</button
                >
                <button
                  class="source-choice"
                  class:active={activeSource === group.key && !active}
                  aria-label={`Edit source ${group.key}`}
                  aria-current={activeSource === group.key && !active ? 'page' : undefined}
                  onclick={() => chooseSource(group.key)}
                  ><strong>{group.label}</strong><small
                    >{group.key} · {group.channels.length} channels</small
                  ></button
                >
              </div>
              {#if expandedSources[group.key] || search}<ul class="channel-list">
                  {#each group.channels as item (item.key)}<li>
                      <button
                        class="channel-choice"
                        class:active={active === item.key}
                        aria-label={`Edit ${item.key}`}
                        aria-current={active === item.key ? 'page' : undefined}
                        onclick={() => chooseChannel(item.key, group.key)}
                        ><span>{item.key.split('.').at(-1)}</span><small
                          >{item.units ?? 'Units unknown'}</small
                        ></button
                      >
                    </li>{/each}
                </ul>{/if}
            </li>{/each}
        </ul>
        {#if !visibleGroups.length}<p>No matching sources or channels.</p>{/if}
      </nav>
      <section aria-label="Retrieval policy editor" class="policy-editor">
        <AnalysisSettings
          archiveId={id}
          {channel}
          requestedChannel={requestedOutput}
          {source}
          channels={metadata.channels}
          applied={applied?.profile ?? null}
          appliedRevision={applied?.saved_id && applied.saved_revision
            ? { id: applied.saved_id, revision: applied.saved_revision }
            : undefined}
          draftStorageKey={`ias:analysis-draft:${id}`}
          expanded={true}
          onapply={apply}
        />
      </section>
    </div>
  {/if}
</main>

<style>
  .settings-page {
    max-width: 1450px;
  }
  .settings-layout {
    display: grid;
    grid-template-columns: minmax(230px, 310px) minmax(0, 1fr);
    gap: 1.25rem;
    align-items: start;
  }
  .channel-picker {
    background: white;
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 1rem;
    min-width: 0;
    position: sticky;
    top: 1rem;
    max-height: 85vh;
    overflow-y: auto;
  }
  h2 {
    font-size: 1.1rem;
  }
  label {
    display: grid;
    gap: 0.35rem;
    margin: 0.75rem 0;
  }
  input {
    min-width: 0;
    width: 100%;
    box-sizing: border-box;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .source-hierarchy > li {
    border-top: 1px solid var(--border);
    padding: 0.5rem 0;
  }
  .source-heading {
    display: flex;
    align-items: center;
    gap: 0.2rem;
  }
  button {
    color: #244654;
    cursor: pointer;
    border: 0;
    background: transparent;
    border-radius: 4px;
  }
  button:focus-visible {
    outline: 2px solid #147d91;
    outline-offset: 1px;
  }
  .disclosure {
    flex: 0 0 1.5rem;
    padding: 0.45rem 0.1rem;
  }
  .source-choice {
    padding: 0.5rem;
    text-align: left;
    min-width: 0;
    flex: 1;
  }
  small {
    display: block;
    color: #637d8a;
    font-size: 0.73rem;
    overflow-wrap: anywhere;
    margin-top: 0.25rem;
  }
  .source-choice strong {
    overflow-wrap: anywhere;
  }
  .channel-list {
    margin-left: 1.3rem;
    padding-left: 0.5rem;
    border-left: 1px solid #d0e1e7;
  }
  .channel-choice {
    width: 100%;
    text-align: left;
    padding: 0.5rem;
    margin: 0.1rem 0;
    font: inherit;
    font-size: 0.87rem;
    overflow-wrap: anywhere;
  }
  button.active {
    background: #e5f2f4;
    color: #0d6879;
  }
  .policy-editor {
    min-width: 0;
  }
  .policy-editor :global(.analysis-settings) {
    margin-top: 0;
  }
  @media (max-width: 850px) {
    .settings-layout {
      grid-template-columns: 1fr;
    }
    .channel-picker {
      position: static;
      max-height: 23rem;
    }
  }
</style>
