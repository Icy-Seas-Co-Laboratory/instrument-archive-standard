<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import type { AnalysisProfileRevision } from '$lib/types';
  import type { AppliedAnalysis } from '$lib/archive-preferences';
  let {
    archiveId,
    value,
    onchange,
    onmanage
  }: {
    archiveId: string;
    value: AppliedAnalysis | null;
    onchange: (value: AppliedAnalysis) => void;
    onmanage: () => void;
  } = $props();
  let profiles = $state<AnalysisProfileRevision[]>([]),
    loading = $state(true),
    error = $state('');
  let selected = $derived(
    !value?.profile
      ? ''
      : profiles.some(
            (item) => item.id === value.saved_id && item.revision === value.saved_revision
          )
        ? value.saved_id!
        : '__snapshot__'
  );
  onMount(() => {
    const controller = new AbortController();
    api
      .analysisProfiles(archiveId, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) profiles = result.profiles;
      })
      .catch((e) => {
        if (!controller.signal.aborted) error = errorMessage(e);
      })
      .finally(() => {
        if (!controller.signal.aborted) loading = false;
      });
    return () => controller.abort();
  });
  function choose(id: string) {
    if (id === '__snapshot__') return;
    const record = profiles.find((item) => item.id === id);
    onchange({
      schema_version: 1,
      profile: record ? JSON.parse(JSON.stringify(record.profile)) : null,
      ...(record ? { saved_id: record.id, saved_revision: record.revision } : {}),
      requires_run: true
    });
  }
</script>

<div class="analysis-profile-picker">
  <label
    >Analysis profile<select
      aria-label="Analysis profile"
      value={selected}
      disabled={loading}
      onchange={(event) => choose(event.currentTarget.value)}
      ><option value="">Original archive policies</option>{#if selected === '__snapshot__'}<option
          value="__snapshot__"
          >{value?.profile?.name} · {value?.saved_revision
            ? 'saved snapshot'
            : 'unsaved preview'}</option
        >{/if}{#each profiles as record (record.id)}<option value={record.id}
          >{record.profile.name} · {record.revision.slice(0, 8)}</option
        >{/each}</select
    ></label
  >
  <a class="button" href={`/archives/${encodeURIComponent(archiveId)}/settings`} onclick={onmanage}
    >Manage archive settings</a
  >
  {#if loading}<span role="status">Loading profiles…</span>{/if}
  {#if error}<span role="status" class="muted"
      >Profiles unavailable: {error}. Original archive policies remain available.</span
    >{/if}
</div>

<style>
  .analysis-profile-picker {
    display: flex;
    flex-wrap: wrap;
    align-items: end;
    gap: 0.75rem;
    padding: 0.75rem 0;
  }
  label {
    display: grid;
    gap: 0.35rem;
    min-width: 180px;
    max-width: 100%;
  }
  select {
    width: 100%;
    max-width: 100%;
  }
  .muted {
    font-size: 0.85rem;
  }
  @media (max-width: 700px) {
    label {
      width: 100%;
      min-width: 0;
    }
  }
</style>
