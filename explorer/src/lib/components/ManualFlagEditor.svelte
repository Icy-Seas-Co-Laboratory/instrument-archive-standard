<script lang="ts">
  import { onMount } from 'svelte';
  import { api, ApiError } from '$lib/api';
  import { errorMessage, utc } from '$lib/format';
  import { flagInput, hiddenTargets, overlaps, timestampNs } from '$lib/manual-flags';
  import type {
    Channel,
    Coverage,
    ManualFlagHistory,
    ManualFlagInput,
    ManualFlagRecord,
    ManualFlagSnapshot
  } from '$lib/types';
  let {
    archiveId,
    channels,
    coverage = {},
    displayed,
    selection,
    queryStart,
    queryEnd,
    onchange,
    onloaded,
    ondraft,
    onclose
  }: {
    archiveId: string;
    channels: Channel[];
    coverage?: Record<string, Coverage>;
    displayed: string[];
    selection?: { start: string; end: string; channel?: string };
    queryStart?: string;
    queryEnd?: string;
    onchange: (snapshot: ManualFlagSnapshot) => void;
    onloaded?: (snapshot: ManualFlagSnapshot) => void;
    ondraft?: (range: { start: string; end: string; channels: string[] }) => void;
    onclose: () => void;
  } = $props();
  let panel: HTMLElement;
  let snapshot = $state<ManualFlagSnapshot | null>(null),
    busy = $state(false),
    error = $state('');
  let start = $state(''),
    end = $state(''),
    targets = $state<string[]>([]),
    severity = $state<3 | 4>(4);
  let reason = $state(''),
    reviewer = $state(''),
    search = $state(''),
    editing = $state<string | undefined>();
  let savedDraft = $state<string | null>(null);
  let definition = $derived(
    JSON.stringify({ start, end, targets: [...targets].sort(), severity, reason, reviewer })
  );
  let review = $state<ManualFlagInput | null>(null),
    conflict = $state(false),
    message = $state('');
  let scope = $state('range'),
    includeRetracted = $state(false),
    retracting = $state<ManualFlagRecord | null>(null),
    changeReason = $state('');
  let history = $state<{ id: string; history: ManualFlagHistory[] } | null>(null);
  let groups = $derived(
    [...new Set(channels.map((c) => c.instrument_key))]
      .map((instrument) => ({
        instrument,
        channels: channels.filter(
          (c) =>
            c.instrument_key === instrument &&
            `${c.key} ${c.long_name ?? ''}`.toLowerCase().includes(search.toLowerCase())
        )
      }))
      .filter((g) => g.channels.length)
  );
  let records = $derived(
    snapshot?.flags.filter(
      (f) =>
        (includeRetracted || f.active) && (scope === 'all' || overlaps(f, queryStart, queryEnd))
    ) ?? []
  );
  let hidden = $derived(hiddenTargets(targets, displayed));
  let beyondCoverage = $derived.by(() => {
    if (!review) return [];
    const from = timestampNs(review.start),
      to = timestampNs(review.end);
    return review.channels.filter((key) => {
      const bounds = coverage[key];
      return (
        (bounds?.start_ns != null && from < BigInt(bounds.start_ns)) ||
        (bounds?.end_ns != null && to > BigInt(bounds.end_ns))
      );
    });
  });
  $effect(() => {
    if (selection) {
      start = selection.start;
      end = selection.end;
      targets = selection.channel ? [selection.channel] : [];
      editing = undefined;
      review = null;
      reason = '';
      severity = 4;
      message = '';
      savedDraft = null;
    }
  });
  $effect(() => {
    ondraft?.({ start, end, channels: savedDraft === definition ? [] : [...targets] });
  });
  async function load() {
    busy = true;
    try {
      snapshot = await api.manualFlags(archiveId);
      onloaded?.(snapshot);
      conflict = false;
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  function reset() {
    savedDraft = null;
    start = queryStart ?? '';
    end = queryEnd ?? '';
    targets = [];
    severity = 4;
    reason = '';
    editing = undefined;
    review = null;
    retracting = null;
    message = '';
    error = '';
  }
  function edit(flag: ManualFlagRecord) {
    editing = flag.id;
    start = utc(flag.start_ns);
    end = utc(flag.end_ns);
    targets = [...flag.channels];
    severity = flag.flag;
    reason = flag.reason;
    reviewer = flag.reviewer ?? '';
    savedDraft = definition;
    review = null;
    retracting = null;
    error = '';
    message = '';
  }
  function choose(key: string, checked: boolean) {
    targets = checked ? [...new Set([...targets, key])] : targets.filter((k) => k !== key);
    review = null;
  }
  function prepare() {
    error = '';
    try {
      review = flagInput({
        start,
        end,
        channels: targets,
        flag: severity,
        reason,
        reviewer,
        expected_revision: snapshot!.revision
      });
    } catch (e) {
      error = errorMessage(e);
    }
  }
  async function save() {
    if (!review || !snapshot) return;
    busy = true;
    error = '';
    const submittedDraft = definition;
    try {
      const result = await api.saveManualFlag(archiveId, review, editing);
      snapshot = result;
      savedDraft = submittedDraft;
      review = null;
      editing = result.flag.id;
      message = 'Flag saved. The previous query is being refreshed with this revision.';
      onchange(result);
    } catch (e) {
      failure(e);
    } finally {
      busy = false;
    }
  }
  function failure(e: unknown) {
    conflict = e instanceof ApiError && e.status === 409;
    error = conflict
      ? 'The archive flags changed in another session. Reload the revision, review your preserved draft, and save again.'
      : errorMessage(e);
    review = null;
  }
  async function retract() {
    if (!snapshot || !retracting || !changeReason.trim()) return;
    busy = true;
    error = '';
    try {
      const result = await api.retractManualFlag(archiveId, retracting.id, {
        expected_revision: snapshot.revision,
        reason: changeReason.trim(),
        reviewer: reviewer.trim() || null
      });
      snapshot = result;
      savedDraft = definition;
      retracting = null;
      changeReason = '';
      message = 'Flag retracted. The previous query is being refreshed.';
      onchange(result);
    } catch (e) {
      failure(e);
    } finally {
      busy = false;
    }
  }
  async function audit(id: string) {
    try {
      history = await api.manualFlagHistory(archiveId, id);
    } catch (e) {
      error = errorMessage(e);
    }
  }
  onMount(() => {
    panel.scrollIntoView({ block: 'start' });
    if (!selection) reset();
    void load();
  });
</script>

<section bind:this={panel} class="manual-editor" aria-label="Manual period flags">
  <header>
    <div>
      <div class="eyebrow">ARCHIVE QUALITY REVIEW</div>
      <h2>Manual period flags</h2>
      <p>
        Archive system time · UTC notation · end exclusive. GPS clock corrections are not applied
        here.
      </p>
    </div>
    <button class="button" onclick={onclose}>Close period flags</button>
  </header>
  {#if error}<p class="notice error" role="alert">{error}</p>{/if}
  {#if conflict}<button class="button" disabled={busy} onclick={load}>Reload flag revision</button
    >{/if}
  {#if message}<p class="notice" role="status">{message}</p>{/if}
  {#if !snapshot}<p role="status">Loading manual flags…</p>{:else}
    <div class="revision">
      <span>{editing ? 'Revise existing interval' : 'New interval'}</span><small
        title={snapshot.revision}>Archive revision {snapshot.revision.slice(0, 12)}</small
      ><button class="text-button" onclick={reset}>New interval</button>
    </div>
    <div class="editor-grid">
      <div>
        <div class="time-fields">
          <label
            >Flag start · inclusive<input
              aria-label="Flag start"
              bind:value={start}
              oninput={() => (review = null)}
              placeholder="2022-07-22T03:27:14.106000001Z"
            /></label
          ><label
            >Flag end · exclusive<input
              aria-label="Flag end"
              bind:value={end}
              oninput={() => (review = null)}
              placeholder="ISO UTC timestamp or decimal nanoseconds"
            /></label
          >
        </div>
        <p class="muted">
          Enter exact ISO timestamps with an offset, or decimal nanoseconds. The interval is [start,
          end).
        </p>
        <label
          >Severity<select
            aria-label="Manual flag severity"
            bind:value={severity}
            onchange={() => (review = null)}
            ><option value={4}>4 · Fail</option><option value={3}>3 · Suspect</option></select
          ></label
        >
        <label
          >Scientific reason <span class="muted">Required; explain the observation or evidence</span
          ><textarea
            aria-label="Flag reason"
            bind:value={reason}
            oninput={() => (review = null)}
            rows="3"
            placeholder="Sensor fouled during this interval; documented in deployment log."
          ></textarea></label
        >
        <label
          >Reviewer <span class="muted">Optional, self-reported</span><input
            aria-label="Flag reviewer"
            bind:value={reviewer}
            oninput={() => (review = null)}
          /></label
        >
      </div>
      <fieldset>
        <legend>Target channels</legend>
        <p>
          <strong>{targets.length} selected</strong> ·
          <span class="hidden-badge">{hidden} not displayed</span>
        </p>
        <p class="muted">These targets are independent of the plotted channel selection.</p>
        <div class="target-actions">
          <button
            class="button"
            disabled={!selection?.channel}
            onclick={() => {
              targets = selection?.channel ? [selection.channel] : [];
              review = null;
            }}>Source channel</button
          ><button
            class="button"
            onclick={() => {
              targets = [...displayed];
              review = null;
            }}>Displayed channels</button
          ><button
            class="button"
            onclick={() => {
              targets = channels.map((c) => c.key);
              review = null;
            }}>All channels</button
          ><button
            class="button"
            onclick={() => {
              targets = [];
              review = null;
            }}>Clear targets</button
          >
        </div>
        <label
          >Find target channel<input
            aria-label="Find flag target"
            bind:value={search}
            placeholder="Channel or instrument"
          /></label
        >
        <div class="target-list">
          {#each groups as group (group.instrument)}<div class="instrument-name">
              {group.instrument}
            </div>
            {#each group.channels as channel (channel.key)}<label class="target"
                ><input
                  type="checkbox"
                  aria-label={`Flag ${channel.key}`}
                  checked={targets.includes(channel.key)}
                  onchange={(event) => choose(channel.key, event.currentTarget.checked)}
                /><span
                  >{channel.key}<small
                    >{channel.units ?? 'Units unknown'}{displayed.includes(channel.key)
                      ? ''
                      : ' · not displayed'}</small
                  ></span
                ></label
              >{/each}{/each}
        </div>
      </fieldset>
    </div>
    {#if review}<div class="review" aria-label="Review manual flag">
        <h3>Review before saving</h3>
        {#if beyondCoverage.length}<p class="notice warning">
            This interval extends beyond known catalog time bounds for {beyondCoverage.length} target
            channel(s). Catalog bounds may be estimated. Saving preserves the complete interval as entered,
            including periods with no observations.
          </p>{/if}
        <p>
          <strong>{review.flag === 4 ? 'Fail' : 'Suspect'}</strong> · {review.channels.length} channels
          · {hidden} not displayed
        </p>
        <p class="mono">{review.start}<br />to {review.end} (exclusive)</p>
        <p>{review.reason}</p>
        <details>
          <summary>Target channel list</summary>
          <ul>
            {#each review.channels as key (key)}<li>{key}</li>{/each}
          </ul>
        </details>
        <p>
          Raw observations and original quality flags are retained. Retrieval applies this interval
          in the backend.
        </p>
        <button class="button primary" disabled={busy || conflict} onclick={save}
          >{busy ? 'Saving…' : 'Save period flag'}</button
        ><button class="button" onclick={() => (review = null)}>Continue editing</button>
      </div>{:else}<button class="button primary" disabled={busy || conflict} onclick={prepare}
        >Review period flag</button
      >{/if}
    <section class="existing">
      <div class="list-heading">
        <h3>Recorded intervals</h3>
        <label
          >Show periods<select aria-label="Flag period scope" bind:value={scope}
            ><option value="range">Current query range</option><option value="all"
              >Entire archive</option
            ></select
          ></label
        ><label class="check"
          ><input type="checkbox" bind:checked={includeRetracted} /> Include retracted</label
        >
      </div>
      {#each records as flag (flag.id)}<article class="flag-record" class:retracted={!flag.active}>
          <div>
            <strong>{flag.flag} · {flag.flag === 4 ? 'Fail' : 'Suspect'}</strong
            >{#if !flag.active}<span> · Retracted</span>{/if}
            <p>{flag.reason}</p>
            <small class="mono">{utc(flag.start_ns)} → {utc(flag.end_ns)} (exclusive)</small>
            <p class="muted">
              {flag.channels.length} channels · {hiddenTargets(flag.channels, displayed)} not displayed
              · {flag.reviewer ?? 'Reviewer not supplied'}
            </p>
          </div>
          <div class="record-actions">
            {#if flag.active}<button class="button" onclick={() => edit(flag)}>Edit interval</button
              ><button
                class="button"
                onclick={() => {
                  retracting = flag;
                  changeReason = '';
                }}>Retract interval</button
              >{/if}<button class="button" onclick={() => audit(flag.id)}>Audit history</button>
          </div>
        </article>{:else}<p class="muted">No recorded intervals in this selection.</p>{/each}
    </section>
    {#if retracting}<div class="review" aria-label="Retract manual flag">
        <h3>Retract interval</h3>
        <p>{retracting.reason}</p>
        <label
          >Retraction reason<textarea
            aria-label="Retraction reason"
            bind:value={changeReason}
            rows="2"></textarea></label
        >
        <p>The history and original reason will remain available.</p>
        <button class="button" onclick={() => (retracting = null)}>Keep interval</button><button
          class="button primary"
          disabled={busy || !changeReason.trim() || conflict}
          onclick={retract}>Confirm retraction</button
        >
      </div>{/if}
    {#if history}<section class="audit" aria-label="Manual flag audit history">
        <h3>Audit history</h3>
        <button class="text-button" onclick={() => (history = null)}>Close history</button
        >{#each history.history as entry (entry.revision)}<article>
            <strong>{entry.operation} · {entry.at}</strong>
            <p>{entry.reason} · {entry.reviewer ?? 'Reviewer not supplied'}</p>
            <details>
              <summary>Revision and exact change</summary>
              <pre>{JSON.stringify(entry, null, 2)}</pre>
            </details>
          </article>{/each}
      </section>{/if}
  {/if}
</section>

<style>
  .manual-editor {
    background: white;
    border: 1px solid #bed2d9;
    border-top: 3px solid #137d90;
    border-radius: 8px;
    padding: 1.4rem;
    margin: 1rem 0 1.5rem;
    box-shadow: 0 3px 12px #16354308;
  }
  header,
  .revision,
  .list-heading,
  .target-actions,
  .record-actions {
    display: flex;
    gap: 0.65rem;
    align-items: center;
    flex-wrap: wrap;
  }
  header {
    justify-content: space-between;
    align-items: start;
  }
  h2 {
    margin: 0.4rem 0;
    font-size: 1.4rem;
  }
  header p,
  .muted {
    font-size: 0.85rem;
    color: #617985;
  }
  .revision {
    border-block: 1px solid #dde7eb;
    padding: 0.8rem 0;
    margin: 0.8rem 0;
    justify-content: space-between;
  }
  .revision span {
    font-weight: 650;
  }
  .revision small {
    color: #617985;
  }
  .editor-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    gap: 1.5rem;
    margin-bottom: 1rem;
  }
  label {
    display: grid;
    gap: 0.35rem;
    margin: 0.7rem 0;
    font-size: 0.9rem;
  }
  input,
  select,
  textarea {
    width: 100%;
    min-width: 0;
    box-sizing: border-box;
  }
  textarea {
    font: inherit;
    border: 1px solid #c8d7de;
    border-radius: 5px;
    padding: 0.65rem;
  }
  fieldset {
    min-width: 0;
    border: 1px solid #d8e3e7;
    border-radius: 6px;
    padding: 0.7rem 1rem;
  }
  legend {
    font-weight: 650;
    padding: 0 0.4rem;
  }
  .target-list {
    max-height: 290px;
    overflow: auto;
  }
  .instrument-name {
    font-weight: 650;
    padding: 0.65rem 0 0.2rem;
    font-size: 0.85rem;
  }
  .target {
    display: flex;
    flex-direction: row;
    align-items: start;
    gap: 0.5rem;
    overflow-wrap: anywhere;
    padding: 0.25rem 0;
  }
  .target input,
  .check input {
    width: auto;
    margin-top: 0.2rem;
  }
  .target small {
    display: block;
    color: #6d8190;
    margin-top: 0.15rem;
  }
  .hidden-badge {
    color: #567282;
    font-size: 0.85rem;
  }
  .target-actions .button {
    font-size: 0.78rem;
    padding: 0.4rem 0.55rem;
  }
  .review {
    background: #eff6f8;
    border: 1px solid #c8dfe5;
    border-radius: 6px;
    padding: 1rem;
    margin: 1rem 0;
  }
  .review .button {
    margin-right: 0.6rem;
  }
  .mono {
    overflow-wrap: anywhere;
    font-size: 0.8rem;
  }
  .existing {
    margin-top: 1.5rem;
    border-top: 1px solid #dde7eb;
  }
  .list-heading h3 {
    margin-right: auto;
  }
  .check {
    display: flex;
    flex-direction: row;
    align-items: center;
    gap: 0.4rem;
  }
  .flag-record {
    display: flex;
    align-items: start;
    justify-content: space-between;
    gap: 1rem;
    border-top: 1px solid #e5ecef;
    padding: 1rem 0;
  }
  .flag-record p {
    margin: 0.5rem 0;
  }
  .record-actions {
    justify-content: end;
  }
  .record-actions .button {
    font-size: 0.8rem;
  }
  .retracted {
    opacity: 0.65;
  }
  .audit article {
    border-top: 1px solid #d8e3e7;
    padding: 0.8rem 0;
  }
  pre {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  @media (max-width: 900px) {
    .editor-grid {
      grid-template-columns: 1fr;
    }
    .flag-record {
      flex-direction: column;
    }
  }
</style>
