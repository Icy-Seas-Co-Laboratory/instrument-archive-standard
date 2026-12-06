<script lang="ts">
  import { onMount, tick } from 'svelte';
  import type { Channel } from '$lib/types';
  import type { ChannelForm } from '$lib/analysis-settings';
  import { logTypeLabel } from '$lib/log-types';
  let {
    channels,
    sourceKey,
    sourceForm,
    oncopy,
    onclose
  }: {
    channels: Channel[];
    sourceKey: string;
    sourceForm: ChannelForm;
    oncopy: (
      targets: string[],
      sections: { temporal: boolean; flags: boolean; units: boolean }
    ) => void;
    onclose: () => void;
  } = $props();
  let dialog: HTMLDialogElement;
  let targets = $state<string[]>([]),
    search = $state(''),
    reviewing = $state(false);
  let temporal = $state(true),
    flags = $state(false),
    units = $state(false);
  let available = $derived(channels.filter((item) => item.key !== sourceKey));
  let groups = $derived(
    [...new Set(available.map((item) => item.stream_key))]
      .map((key) => ({
        key,
        label: logTypeLabel(available.find((item) => item.stream_key === key)!.instrument_key),
        channels: available.filter(
          (item) =>
            item.stream_key === key &&
            `${item.key} ${item.long_name ?? ''}`.toLowerCase().includes(search.toLowerCase())
        )
      }))
      .filter((item) => item.channels.length)
  );
  function select(keys: string[], checked: boolean) {
    targets = checked
      ? [...new Set([...targets, ...keys])]
      : targets.filter((key) => !keys.includes(key));
    reviewing = false;
  }
  async function reviewCopy() {
    reviewing = true;
    await tick();
    dialog.querySelector<HTMLElement>('[data-copy-review]')?.focus();
  }
  async function continueChoosing() {
    reviewing = false;
    await tick();
    dialog
      .querySelector<HTMLInputElement>('input[placeholder="Channel or instrument name"]')
      ?.focus();
  }
  onMount(() => {
    dialog.showModal();
  });
</script>

<dialog bind:this={dialog} aria-labelledby="copy-channel-title" {onclose}>
  <header>
    <div>
      <div class="eyebrow">CHANNEL DRAFTS</div>
      <h2 id="copy-channel-title">Copy settings to specific channels</h2>
    </div>
    <button class="button" onclick={() => dialog.close()} aria-label="Close settings copy"
      >Close</button
    >
  </header>
  <p>Source: <code>{sourceKey}</code>. Copying changes drafts only; save the profile when ready.</p>
  <div hidden={reviewing}>
    <fieldset>
      <legend>Settings to copy</legend>
      <label
        ><input type="checkbox" bind:checked={temporal} onchange={() => (reviewing = false)} /> Input
        eligibility, filtering and interpolation</label
      >
      <label
        ><input type="checkbox" bind:checked={flags} onchange={() => (reviewing = false)} /> Output flagging</label
      >
      <label
        ><input type="checkbox" bind:checked={units} onchange={() => (reviewing = false)} /> Output units
        and numeric conversion</label
      >
    </fieldset>
    {#if flags || units}<p class="notice warning">
        Choose scientifically compatible targets. Flag thresholds use output units, and numeric
        conversions depend on each channel's input units. Channel names are never copied.
      </p>{/if}
    <label class="search"
      >Find target channel<input
        bind:value={search}
        placeholder="Channel or instrument name"
      /></label
    >
    <p aria-live="polite">
      <strong>{targets.length} target {targets.length === 1 ? 'channel' : 'channels'}</strong
      >{#if search}
        · selections outside the search remain selected{/if}
    </p>
    <div class="target-actions">
      <button
        class="button"
        onclick={() =>
          select(
            groups.flatMap((group) => group.channels.map((item) => item.key)),
            true
          )}>Select matching channels</button
      ><button
        class="button"
        onclick={() => {
          targets = [];
          reviewing = false;
        }}>Clear targets</button
      >
    </div>
    <div class="targets">
      {#each groups as group (group.key)}<fieldset>
          <legend>{group.label} · {group.key}</legend>
          <label
            ><input
              type="checkbox"
              aria-label={`Copy to source ${group.key}`}
              checked={group.channels.every((item) => targets.includes(item.key))}
              onchange={(event) =>
                select(
                  group.channels.map((item) => item.key),
                  event.currentTarget.checked
                )}
            /> All matching channels in this source</label
          >
          {#each group.channels as item (item.key)}<label class="channel"
              ><input
                type="checkbox"
                aria-label={`Copy to ${item.key}`}
                checked={targets.includes(item.key)}
                onchange={(event) => select([item.key], event.currentTarget.checked)}
              /><span
                >{item.key}<small>{item.units ?? 'Units unknown'} · {item.value_type}</small></span
              ></label
            >{/each}
        </fieldset>{/each}
      {#if !groups.length}<p>No matching channels.</p>{/if}
    </div>
  </div>
  {#if reviewing}<section class="notice" aria-label="Review settings copy">
      <h3 tabindex="-1" data-copy-review>Review settings copy</h3>
      <p>Replace the chosen settings on these {targets.length} channel drafts:</p>
      <ul>
        {#each targets as key (key)}<li><code>{key}</code></li>{/each}
      </ul>
      {#if temporal}<dl class="policy-summary">
          <dt>Input QC</dt>
          <dd>
            {[
              sourceForm.acceptPass ? '1' : '',
              sourceForm.acceptUnknown ? '2' : '',
              sourceForm.acceptSuspect ? '3' : '',
              sourceForm.acceptFail ? '4' : ''
            ]
              .filter(Boolean)
              .join(', ') || 'No eligible flags'}
          </dd>
          <dt>Filter</dt>
          <dd>
            {sourceForm.smoothing}{#if sourceForm.smoothing === 'lowpass'}
              · time constant {sourceForm.constant} s · warm-up {sourceForm.warmup} s · gap reset {sourceForm.gap}
              s{:else if ['mean', 'median'].includes(sourceForm.smoothing)}
              · {sourceForm.window} s · {sourceForm.alignment} · minimum {sourceForm.minimum} samples
              · maximum gap {sourceForm.gap} s{/if}
          </dd>
          <dt>Evaluation</dt>
          <dd>
            {#if sourceForm.evaluation === 'aggregation'}{sourceForm.aggregation} · {sourceForm.aggregationWindow}
              s · {sourceForm.aggregationAlignment} · minimum {sourceForm.aggregationMinimum} samples{:else}{sourceForm.interpolation}{#if !['inherit', 'none'].includes(sourceForm.interpolation)}
                · limit {sourceForm.limit} s{/if}{#if sourceForm.interpolation === 'circular_linear'}
                · period {sourceForm.period}{/if}{/if}
          </dd>
        </dl>{/if}
      {#if flags}<dl class="policy-summary">
          <dt>Output flagging</dt>
          <dd>
            Range: {sourceForm.range ? `${sourceForm.lower} to ${sourceForm.upper}` : 'disabled'}
          </dd>
          <dd>
            Rate: {sourceForm.rate ? `${sourceForm.maximumRate} output units/second` : 'disabled'}
          </dd>
          <dd>
            Flatline: {sourceForm.flatline
              ? `${sourceForm.flatlineWindow} samples; tolerance ${sourceForm.flatlineTolerance}`
              : 'disabled'}
          </dd>
        </dl>{/if}
      <p>
        {temporal
          ? `Temporal policy: ${sourceForm.smoothing} filter; ${sourceForm.evaluation === 'aggregation' ? sourceForm.aggregation + ' aggregation' : sourceForm.interpolation + ' interpolation'}.`
          : ''}
        {flags ? 'Output flagging included.' : ''}
        {units
          ? `Units/conversion included: ${sourceForm.units || 'original units'}; × ${sourceForm.scale} + ${sourceForm.offset}.`
          : ''}
      </p>
      <button
        class="button primary"
        onclick={() => {
          oncopy(targets, { temporal, flags, units });
          dialog.close();
        }}>Copy settings to {targets.length} {targets.length === 1 ? 'channel' : 'channels'}</button
      >
      <button class="button" onclick={continueChoosing}>Continue choosing</button>
    </section>{:else}<button
      class="button primary"
      disabled={!targets.length || !(temporal || flags || units)}
      onclick={reviewCopy}>Review settings copy</button
    >{/if}
</dialog>

<style>
  dialog {
    width: min(760px, calc(100vw - 2rem));
    max-height: calc(100dvh - 3rem);
    box-sizing: border-box;
    border: 1px solid #c6d9e0;
    border-top: 4px solid #147d91;
    border-radius: 9px;
    padding: 1.4rem;
    color: #193542;
  }
  dialog::backdrop {
    background: #102c3a99;
  }
  header {
    display: flex;
    align-items: start;
    justify-content: space-between;
    gap: 1rem;
  }
  h2 {
    margin-top: 0.3rem;
    font-size: 1.3rem;
  }
  p,
  code,
  legend {
    overflow-wrap: anywhere;
  }
  fieldset {
    border: 1px solid #d7e2e7;
    border-radius: 6px;
    padding: 0.7rem;
    min-width: 0;
    margin: 0.8rem 0;
  }
  label {
    display: flex;
    flex-direction: row;
    align-items: center;
    gap: 0.5rem;
    margin: 0.6rem 0;
  }
  .search {
    display: grid;
  }
  .search input {
    min-width: 0;
    width: 100%;
    box-sizing: border-box;
  }
  .targets {
    max-height: 30vh;
    overflow-y: auto;
  }
  .channel {
    padding-left: 0.7rem;
  }
  .channel span {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  small {
    display: block;
    color: #657c88;
    margin-top: 0.2rem;
  }
  .target-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
  }
  .policy-summary {
    font-size: 0.85rem;
  }
  .policy-summary dt {
    font-weight: 650;
    margin-top: 0.4rem;
  }
  .policy-summary dd {
    margin: 0.2rem 0 0.5rem;
  }
  .notice ul {
    max-height: 10rem;
    overflow-y: auto;
  }
  @media (max-width: 600px) {
    dialog {
      padding: 1rem;
    }
    header {
      flex-wrap: wrap;
    }
  }
</style>
