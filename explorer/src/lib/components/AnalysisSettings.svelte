<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import TemporalSettings from './TemporalSettings.svelte';
  import CopyChannelSettings from './CopyChannelSettings.svelte';
  import { isDesktop } from '$lib/desktop';
  import { api } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import {
    channelForm,
    copyTemporalSettings,
    newProfile,
    profileWithForms,
    type ChannelForm
  } from '$lib/analysis-settings';
  import {
    transformationChannels,
    validateTransformationBindings
  } from '$lib/transformation-settings';
  import TransformationEditor from './TransformationEditor.svelte';
  import type {
    AnalysisProfile,
    AnalysisProfileRevision,
    Channel,
    TransformationStep
  } from '$lib/types';
  let {
    archiveId,
    channel: storedChannel,
    channels,
    requestedChannel,
    source,
    applied,
    appliedRevision,
    draftStorageKey,
    expanded = false,
    onapply
  }: {
    archiveId: string;
    channel: Channel | null;
    requestedChannel?: string;
    channels: Channel[];
    source?: { key: string; label: string; channels: Channel[] };
    applied: AnalysisProfile | null;
    appliedRevision?: { id: string; revision: string };
    draftStorageKey?: string;
    expanded?: boolean;
    onapply: (
      profile: AnalysisProfile | null,
      saved?: AnalysisProfileRevision
    ) => void | Promise<void>;
  } = $props();
  let profiles = $state<AnalysisProfileRevision[]>([]),
    selected = $state(''),
    busy = $state(false),
    error = $state(''),
    message = $state('');
  let draft = $state<AnalysisProfile>(newProfile()),
    forms = $state<Record<string, ChannelForm>>({});
  let outputSelection = $state<string>();
  let outputs = $derived(transformationChannels(draft.transformations, channels));
  let selectedOutput = $derived(
    outputs.find(
      (item) => item.key === (outputSelection ?? (storedChannel ? undefined : requestedChannel))
    )
  );
  let channel = $derived(selectedOutput ?? storedChannel);
  let outputStep = $derived(
    draft.transformations?.find((step) => step.output === selectedOutput?.key)
  );
  let editableChannels = $derived([...channels, ...outputs]);
  $effect(() => {
    const activeSource = storedChannel?.key ?? source?.key;
    if (activeSource) outputSelection = undefined;
  });
  let imported = $state('');
  let portable = $state('');
  let copying = $state<{ key: string; form: ChannelForm } | null>(null);
  let hydrated = $state(false),
    profileGeneration = $state(0);
  let sourceForm = $state<ChannelForm | null>(null);
  let sourceTargets = $derived(
    source?.channels.filter((item) => /^(?:float|u?int)\d+$/.test(item.value_type)) ?? []
  );
  let sourceMixed = $derived(
    sourceTargets.length > 1 &&
      sourceTargets.some(
        (item) =>
          JSON.stringify(
            copyTemporalSettings(
              forms[item.key] ?? channelForm(draft.channels[item.key]),
              channelForm()
            )
          ) !==
          JSON.stringify(
            copyTemporalSettings(
              forms[sourceTargets[0].key] ?? channelForm(draft.channels[sourceTargets[0].key]),
              channelForm()
            )
          )
      )
  );
  $effect(() => {
    if (!hydrated) return;
    const scope = { key: channel ? null : source?.key, generation: profileGeneration };
    if (scope.key && sourceTargets.length) {
      sourceForm = untrack(() =>
        structuredClone(
          $state.snapshot(
            forms[sourceTargets[0].key] ?? channelForm(draft.channels[sourceTargets[0].key])
          )
        )
      );
    } else sourceForm = null;
  });
  function editSource() {
    if (!sourceForm) return;
    for (const item of sourceTargets)
      forms[item.key] = copyTemporalSettings(
        sourceForm,
        forms[item.key] ?? channelForm(draft.channels[item.key])
      );
  }
  const desktop = isDesktop();
  let baseRevision = $state<AnalysisProfileRevision | null>(null);
  let localDraftNotice = $state('');
  let restoredDraft = false;
  let original = $derived(
    baseRevision?.id === selected
      ? baseRevision
      : profiles.find((profile) => profile.id === selected)
  );
  let form = $derived(channel ? forms[channel.key] : null);
  let activeName = $derived(applied?.name ?? 'Original archive policies');
  $effect(() => {
    if (channel && !forms[channel.key])
      forms[channel.key] = channelForm(draft.channels[channel.key]);
  });
  async function load() {
    try {
      profiles = (await api.analysisProfiles(archiveId)).profiles;
      if (!restoredDraft && appliedRevision) {
        const saved = profiles.find(
          (item) => item.id === appliedRevision.id && item.revision === appliedRevision.revision
        );
        if (saved) {
          selected = saved.id;
          baseRevision = saved;
        }
      }
    } catch (e) {
      error = errorMessage(e);
    }
  }
  onMount(() => {
    if (draftStorageKey) {
      try {
        const restored = JSON.parse(
          localStorage.getItem(draftStorageKey) ??
            (draftStorageKey.startsWith('ias:')
              ? localStorage.getItem(`tas:${draftStorageKey.slice(4)}`)
              : null) ??
            'null'
        );
        if (
          restored?.profile?.schema_version === 1 &&
          restored.profile.channels &&
          restored.forms &&
          typeof restored.forms === 'object'
        ) {
          draft = restored.profile;
          forms = Object.fromEntries(
            [...channels, ...transformationChannels(draft.transformations, channels)]
              .filter(
                (item) => restored.forms[item.key] && typeof restored.forms[item.key] === 'object'
              )
              .map((item) => {
                const defaults = channelForm(draft.channels[item.key]);
                const candidate = restored.forms[item.key];
                return [
                  item.key,
                  Object.fromEntries(
                    Object.entries(defaults).map(([key, value]) => [
                      key,
                      typeof candidate[key] === typeof value ||
                      (typeof value === 'number' && candidate[key] == null)
                        ? candidate[key]
                        : value
                    ])
                  ) as unknown as ChannelForm
                ];
              })
          );
          selected = typeof restored.selected === 'string' ? restored.selected : '';
          baseRevision = restored.baseRevision ?? null;
          restoredDraft = true;
          localDraftNotice =
            'Local draft restored. Save and use in Explorer when ready, or preview without saving.';
        } else if (applied) {
          draft = JSON.parse(JSON.stringify(applied));
          forms = {};
        }
      } catch {
        localDraftNotice = 'The previous local draft could not be restored.';
      }
    } else if (applied) {
      draft = JSON.parse(JSON.stringify(applied));
      forms = {};
    }
    hydrated = true;
    void load();
  });
  $effect(() => {
    if (hydrated && draftStorageKey) {
      try {
        localStorage.setItem(
          draftStorageKey,
          JSON.stringify({ profile: draft, forms, selected, baseRevision })
        );
      } catch {
        localDraftNotice =
          'This browser cannot retain local drafts. Save the profile before leaving this page.';
      }
    }
  });
  function choose() {
    profileGeneration += 1;
    copying = null;
    error = '';
    message = '';
    baseRevision = profiles.find((profile) => profile.id === selected) ?? null;
    draft = original ? structuredClone($state.snapshot(original.profile)) : newProfile();
    forms = {};
  }
  function collect() {
    const profile = profileWithForms(
      $state.snapshot(draft),
      $state.snapshot(forms),
      editableChannels
    );
    validateTransformationBindings(profile, channels);
    return profile;
  }
  async function preview() {
    try {
      const profile = collect();
      const unchanged =
        original &&
        Object.keys(forms).every((key) => key in original.profile.channels) &&
        JSON.stringify(profile) ===
          JSON.stringify(
            profileWithForms(
              $state.snapshot(original.profile),
              Object.fromEntries(
                Object.keys(forms).map((key) => [key, channelForm(original.profile.channels[key])])
              ),
              editableChannels
            )
          );
      if (profile.transformations?.length) {
        busy = true;
        await api.validateTransformations(archiveId, profile);
      }
      if (unchanged) await onapply(profile, $state.snapshot(original));
      else await onapply(profile);
      error = '';
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function save(copy = false, use = false) {
    try {
      const profile = collect();
      const captured = JSON.stringify($state.snapshot({ draft, forms }));
      busy = true;
      error = '';
      const revision = await api.saveAnalysisProfile(
        archiveId,
        profile,
        copy ? undefined : original?.id,
        copy ? undefined : original?.revision
      );
      profiles = [...profiles.filter((item) => item.id !== revision.id), revision];
      selected = revision.id;
      baseRevision = revision;
      const changed = captured !== JSON.stringify($state.snapshot({ draft, forms }));
      if (!changed) {
        draft = structuredClone(revision.profile);
        forms = {};
        profileGeneration += 1;
      }
      message = `Saved profile revision ${revision.revision.slice(0, 12)} in the archive.${changed ? ' Your newer edits are still an unsaved draft.' : ''}`;
      if (use && !changed) await onapply(revision.profile, revision);
      else if (use) message += ' Save again to use your latest edits in Explorer.';
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function restore() {
    try {
      await onapply(null);
      message = 'Original archive policies restored.';
      error = '';
    } catch (e) {
      error = errorMessage(e);
    }
  }
  function download() {
    try {
      const blob = new Blob([JSON.stringify(collect(), null, 2) + '\n'], {
        type: 'application/json'
      });
      const url = URL.createObjectURL(blob),
        link = document.createElement('a');
      link.href = url;
      link.download = 'ias-analysis-profile.json';
      link.click();
      URL.revokeObjectURL(url);
      error = '';
    } catch (e) {
      error = errorMessage(e);
    }
  }
  function showPortable() {
    try {
      portable = JSON.stringify(collect(), null, 2);
      error = '';
    } catch (e) {
      error = errorMessage(e);
    }
  }
  function copySettings() {
    if (channel && form)
      copying = { key: channel.key, form: structuredClone($state.snapshot(form)) };
  }
  function copied(
    targets: string[],
    sections: { temporal: boolean; flags: boolean; units: boolean }
  ) {
    if (!copying) return;
    for (const key of targets) {
      let target = forms[key] ?? channelForm(draft.channels[key]);
      if (sections.temporal) target = copyTemporalSettings(copying.form, target);
      if (sections.flags)
        for (const field of [
          'range',
          'lower',
          'upper',
          'rate',
          'maximumRate',
          'flatline',
          'flatlineWindow',
          'flatlineTolerance'
        ] as const)
          Object.assign(target, { [field]: copying.form[field] });
      if (sections.units)
        target = {
          ...target,
          units: copying.form.units,
          scale: copying.form.scale,
          offset: copying.form.offset
        };
      forms[key] = target;
    }
    sourceForm = null;
    message = `Copied settings to ${targets.length} channel drafts. Save and use in Explorer when ready.`;
  }
  function importProfile() {
    try {
      const parsed = JSON.parse(imported);
      const profile = parsed.profile ?? parsed;
      if (
        profile.schema_version !== 1 ||
        typeof profile.name !== 'string' ||
        !profile.channels ||
        typeof profile.channels !== 'object' ||
        Array.isArray(profile.channels) ||
        (profile.transformations !== undefined && !Array.isArray(profile.transformations))
      )
        throw new Error(
          'Paste an IAS analysis profile with schema_version 1, a name, and channel settings.'
        );
      for (const key of Object.keys(profile.channels)) {
        if (
          !channels.some((item) => item.key === key) &&
          !profile.transformations?.some((step: TransformationStep) => step.output === key)
        )
          throw new Error(`This archive does not contain ${key}.`);
        const setting = profile.channels[key];
        if (!setting || typeof setting !== 'object' || Array.isArray(setting))
          throw new Error(`Invalid settings for ${key}.`);
        channelForm(setting);
      }
      draft = structuredClone(profile);
      forms = {};
      profileGeneration += 1;
      selected = '';
      baseRevision = null;
      error = '';
      message = 'Profile imported as a draft. Review, then save and use in Explorer.';
    } catch (e) {
      error = errorMessage(e);
    }
  }
</script>

<details class="analysis-settings" open={expanded}>
  <summary>Analysis and channel settings <span>{activeName}</span></summary>
  <div class="settings-body">
    <div class="profile-status" aria-label="Analysis profile status">
      <div><small>CURRENTLY USED IN EXPLORER</small><strong>{activeName}</strong></div>
      <div><small>EDITING DRAFT</small><strong>{draft.name || 'Untitled local draft'}</strong></div>
      <div>
        <small>REVISION</small><strong
          >{original ? original.revision.slice(0, 12) : 'Unsaved draft'}</strong
        >
      </div>
    </div>
    <ol class="pipeline" aria-label="Retrieval processing stages">
      <li>Source values</li>
      <li>Temporal smoothing</li>
      <li>Evaluation</li>
      <li>Output quality</li>
    </ol>
    <p>
      Prepare reusable outputs without changing acquisition records or historical policies. The same
      applied profile is used for plots, full-resolution pages, and CSV.
    </p>
    {#if draftStorageKey}<p class="notice" role="status">
        {localDraftNotice ||
          'Draft edits are kept on this computer. Save and use in Explorer stores an archive revision. Preview without saving uses a temporary local snapshot.'}
      </p>{/if}
    <div class="profile-controls">
      <label
        >Saved profile<select
          aria-label="Saved analysis profile"
          value={selected}
          disabled={busy}
          onchange={(event) => {
            selected = event.currentTarget.value;
            choose();
          }}
          ><option value="">New profile</option>{#each profiles as item (item.id)}<option
              value={item.id}>{item.profile.name} · {item.revision.slice(0, 8)}</option
            >{/each}</select
        ></label
      >
      <button class="button" onclick={restore}>Use original archive policies</button>
      <button class="button" onclick={load}>Refresh profiles</button>
    </div>
    <label>Profile name<input bind:value={draft.name} maxlength="200" /></label>
    <label
      >Description<textarea bind:value={draft.description} rows="2" maxlength="4000"
      ></textarea></label
    >
    {#if original}<p class="muted">
        Saved revision <code>{original.revision.slice(0, 16)}</code> · {original.created_at}. Saving
        creates a new immutable revision.
      </p>{/if}
    {#key `${selected}:${profileGeneration}`}
      <TransformationEditor
        {archiveId}
        {channels}
        preferredStream={source?.key ?? channel?.stream_key}
        rawChannels={draft.raw_channels}
        steps={draft.transformations ?? []}
        onchange={(steps) => {
          const nextKeys = new Set(steps.map((step) => step.output));
          for (const output of outputs) {
            if (!nextKeys.has(output.key)) {
              delete forms[output.key];
              delete draft.channels[output.key];
            }
          }
          if (steps.length) draft.transformations = steps;
          else delete draft.transformations;
        }}
      />
    {/key}
    {#if outputs.length}
      <label
        >Recipe output settings<select
          value={selectedOutput?.key ?? ''}
          onchange={(event) => (outputSelection = event.currentTarget.value)}
        >
          <option value="">{storedChannel?.key ?? 'Source channel settings'}</option>
          {#each outputs as output (output.key)}<option value={output.key}>{output.key}</option
            >{/each}
        </select></label
      >
    {/if}
    {#if !channel && source}
      <section aria-label="Source processing settings">
        <div class="eyebrow">SOURCE LOG</div>
        <h3>{source.label}</h3>
        <p class="muted"><code>{source.key}</code> · {source.channels.length} channels</p>
        <p>
          Changes here update the drafts for all {sourceTargets.length} scalar numeric channels in this
          source. Channel names, units, conversions, and output flagging stay specific to each channel.
        </p>
        {#if sourceMixed}<p class="notice warning">
            These channels currently use different temporal settings. The controls start from the
            first numeric channel. Editing a control replaces the temporal settings for all numeric
            channels in this source.
          </p>{/if}
        {#if sourceTargets.length !== source.channels.length}<p class="notice">
            {source.channels.length - sourceTargets.length} non-numeric or array channels keep their individual
            policies. Select a child channel to edit it.
          </p>{/if}
        {#if sourceForm}<TemporalSettings
            bind:form={sourceForm}
            eligibility={true}
            onedit={editSource}
          />{:else}<p>
            No scalar numeric channels in this source. Select a child channel to edit its policy.
          </p>{/if}
      </section>
    {/if}
    {#if channel && form}
      <h3>Channel: {channel.key}</h3>
      <p class="muted">
        Choose a channel in the instrument tree to edit it. Drafts for other channels are retained.
        Save and use in Explorer when ready. Preview without saving leaves the archived profile
        unchanged.
      </p>
      {#if !outputStep}<button class="button" onclick={copySettings}
          >Copy settings to specific channels…</button
        >{/if}
      <fieldset>
        <legend>1. Source values and metadata</legend>
        <div class="fields">
          <label
            >Display name<input
              bind:value={form.displayName}
              placeholder={channel.key}
              maxlength="256"
            /></label
          >{#if !outputStep}<label
              >Output units<input
                bind:value={form.units}
                placeholder={channel.units ?? 'Unknown'}
                maxlength="128"
              /></label
            >{/if}
        </div>
        {#if !outputStep}<p class="muted">
            A label correction uses scale 1 and offset 0. A numeric conversion uses output = input ×
            scale + offset and requires explicit output units.
          </p>
          <div class="fields">
            <label>Scale<input type="number" step="any" bind:value={form.scale} /></label><label
              >Offset<input type="number" step="any" bind:value={form.offset} /></label
            >
          </div>{/if}
        {#if !outputStep}<label class="check"
            ><input
              type="checkbox"
              checked={draft.raw_channels?.includes(channel.key) ?? false}
              onchange={(event) => {
                if (!channel) return;
                const next = (draft.raw_channels ?? []).filter((key) => key !== channel?.key);
                if (event.currentTarget.checked) next.push(channel.key);
                if (next.length) draft.raw_channels = next;
                else delete draft.raw_channels;
              }}
            /> Start with stored raw values</label
          >{/if}
        <div class="eligible">
          <span>Eligible source flags</span><label
            ><input type="checkbox" bind:checked={form.acceptPass} /> Pass</label
          ><label><input type="checkbox" bind:checked={form.acceptUnknown} /> Not evaluated</label
          ><label><input type="checkbox" bind:checked={form.acceptSuspect} /> Suspect</label><label
            ><input type="checkbox" bind:checked={form.acceptFail} /> Fail</label
          >
        </div>
        <p class="muted">
          Missing samples are never eligible. Original source flags are retained separately from
          output flags.
        </p>
      </fieldset>
      <TemporalSettings
        bind:form
        numbered={true}
        allowSmoothing={outputStep?.stage !== 'derived'}
      />
      <fieldset>
        <legend>4. Flag processed outputs</legend>
        <label class="check"
          ><input type="checkbox" bind:checked={form.range} /> Flag values outside an acceptable range</label
        >{#if form.range}<div class="fields">
            <label
              >Minimum (output units)<input
                type="number"
                step="any"
                bind:value={form.lower}
              /></label
            ><label
              >Maximum (output units)<input
                type="number"
                step="any"
                bind:value={form.upper}
              /></label
            >
          </div>{/if}
        <label class="check"
          ><input type="checkbox" bind:checked={form.rate} /> Flag excessive absolute rate of change</label
        >{#if form.rate}<label
            >Maximum absolute rate (output units / second)<input
              type="number"
              min="0.000000001"
              step="any"
              bind:value={form.maximumRate}
            /></label
          >{/if}
        <label class="check"
          ><input type="checkbox" bind:checked={form.flatline} /> Flag flatlined outputs</label
        >{#if form.flatline}<div class="fields">
            <label
              >Consecutive output samples<input
                type="number"
                min="2"
                step="1"
                bind:value={form.flatlineWindow}
              /></label
            ><label
              >Allowed variation (output units)<input
                type="number"
                min="0"
                step="any"
                bind:value={form.flatlineTolerance}
              /></label
            >
          </div>{/if}
        <p class="muted">
          Flagging follows interpolation. Insufficient history is reported, and new flags do not
          erase source quality. QC display filtering only changes which flagged results are shown.
        </p>
      </fieldset>
    {/if}
    <div class="actions">
      <button class="button primary" disabled={busy} onclick={() => save(false, true)}
        >{busy ? 'Saving…' : 'Save and use in Explorer'}</button
      >
      <button class="button" disabled={busy} onclick={preview}>Preview without saving</button>
    </div>
    <p class="action-help">
      Save and use creates a revision in the archive, then opens Explorer with that saved profile.
      Preview uses the current draft on this computer only. Both leave query mode, channel
      selection, and time range in Explorer; select Run query there to load data.
    </p>
    <details>
      <summary>More profile actions</summary>
      <div class="secondary-actions">
        <button class="button" disabled={busy} onclick={() => save()}>Save profile only</button>
        {#if original}<button class="button" disabled={busy} onclick={() => save(true)}
            >Save as new profile</button
          >{/if}
        <button class="button" disabled={busy} onclick={choose}>Revert draft</button>
        <button class="button" onclick={showPortable}>Show portable profile JSON</button>
        {#if !desktop}<button class="button" onclick={download}>Download profile JSON</button>{/if}
      </div>
    </details>
    {#if portable}<label
        >Portable profile JSON<textarea readonly value={portable} rows="8" spellcheck="false"
        ></textarea></label
      >
      <p class="muted">
        Copy this definition to import it elsewhere. Saved profiles also travel inside the archive,
        and CSV export provides a processing manifest.
      </p>{/if}
    {#if message}<p class="notice" role="status">{message}</p>{/if}{#if error}<p
        class="notice error"
        role="alert"
      >
        {error}
      </p>{/if}
    <details>
      <summary>Import a portable profile</summary><label
        >Profile JSON<textarea bind:value={imported} rows="5" spellcheck="false"></textarea></label
      ><button class="button" onclick={importProfile}>Load profile draft</button>
      <p class="muted">
        Imported profiles are validated against this archive when applied or saved.
      </p>
    </details>
  </div>
</details>
{#if copying}<CopyChannelSettings
    {channels}
    sourceKey={copying.key}
    sourceForm={copying.form}
    oncopy={copied}
    onclose={() => (copying = null)}
  />{/if}

<style>
  .analysis-settings {
    border: 1px solid var(--border, #d7e2e7);
    border-radius: 6px;
    margin: 1rem 0;
    background: white;
  }
  summary {
    cursor: pointer;
    padding: 1rem;
    font-weight: 600;
  }
  summary span {
    margin-left: 1rem;
    font-weight: 400;
    color: #607b89;
  }
  .profile-status {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
    gap: 1rem;
    padding: 1rem;
    background: #f0f5f7;
    border: 1px solid #dde7eb;
    border-radius: 6px;
  }
  .profile-status small,
  .profile-status strong {
    display: block;
    overflow-wrap: anywhere;
  }
  .profile-status small {
    font-size: 0.65rem;
    color: #657e8a;
    letter-spacing: 0.1em;
    margin-bottom: 0.4rem;
  }
  .profile-status strong {
    font-size: 0.9rem;
  }
  .pipeline {
    display: flex;
    list-style: none;
    counter-reset: stage;
    gap: 0.65rem;
    flex-wrap: wrap;
    padding: 0;
    margin: 1.2rem 0;
  }
  .pipeline li {
    font-size: 0.8rem;
    color: #4d6a77;
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }
  .pipeline li::before {
    counter-increment: stage;
    content: counter(stage);
    border: 1px solid #b8cfd6;
    border-radius: 50%;
    width: 1.4rem;
    height: 1.4rem;
    display: inline-grid;
    place-items: center;
    color: #147d91;
  }
  .secondary-actions {
    display: flex;
    gap: 0.6rem;
    flex-wrap: wrap;
  }
  .action-help {
    font-size: 0.82rem;
    color: #536f7d;
  }
  .actions {
    position: sticky;
    bottom: 0;
    background: #fffffffa;
    border-top: 1px solid #d7e2e7;
    padding: 1rem 0 0.5rem;
    z-index: 2;
  }
  .settings-body {
    padding: 0 1rem 1rem;
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    margin: 0.6rem 0;
  }
  input,
  select,
  textarea {
    width: 100%;
    box-sizing: border-box;
  }
  input[type='checkbox'] {
    width: auto;
  }
  .fields,
  .profile-controls {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 0.75rem;
    align-items: end;
  }
  .eligible,
  .actions {
    display: flex;
    gap: 0.6rem 1rem;
    flex-wrap: wrap;
    align-items: center;
  }
  .eligible label,
  .check {
    display: flex;
    flex-direction: row;
    align-items: center;
  }
  fieldset {
    border: 1px solid #d7e2e7;
    padding: 1rem;
    border-radius: 7px;
    border-left: 3px solid #a9cbd3;
    margin: 1rem 0;
    min-width: 0;
  }
  legend {
    font-weight: 600;
    padding: 0 0.35rem;
  }
  .muted {
    font-size: 0.88rem;
  }
  h3,
  p {
    overflow-wrap: anywhere;
  }
  code {
    word-break: break-all;
  }
</style>
