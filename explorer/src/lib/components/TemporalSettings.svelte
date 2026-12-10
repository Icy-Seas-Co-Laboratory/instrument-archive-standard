<script lang="ts">
  import type { ChannelForm } from '$lib/analysis-settings';
  let {
    form = $bindable(),
    numbered = false,
    eligibility = false,
    allowSmoothing = true,
    onedit
  }: {
    form: ChannelForm;
    numbered?: boolean;
    eligibility?: boolean;
    allowSmoothing?: boolean;
    onedit?: () => void;
  } = $props();
</script>

<div
  role="group"
  aria-label="Temporal settings"
  oninput={() => onedit?.()}
  onchange={() => onedit?.()}
>
  {#if eligibility}<fieldset>
      <legend>Eligible source observations</legend>
      <div class="eligible">
        <label><input type="checkbox" bind:checked={form.acceptPass} /> Pass</label>
        <label><input type="checkbox" bind:checked={form.acceptUnknown} /> Not evaluated</label>
        <label><input type="checkbox" bind:checked={form.acceptSuspect} /> Suspect</label>
        <label><input type="checkbox" bind:checked={form.acceptFail} /> Fail</label>
      </div>
    </fieldset>{/if}
  {#if allowSmoothing}<fieldset>
      <legend>{numbered ? '2. ' : ''}Temporal filtering / smoothing</legend>
      <label
        >Filter method<select bind:value={form.smoothing}
          ><option value="none">None</option><option value="mean">Time-window mean</option><option
            value="median">Time-window median</option
          ><option value="lowpass">Exponential low-pass</option></select
        ></label
      >
      {#if form.smoothing === 'mean' || form.smoothing === 'median'}<div class="fields">
          <label
            >Window duration (seconds)<input
              type="number"
              min="0.000000001"
              step="any"
              bind:value={form.window}
            /></label
          ><label
            >Window alignment<select bind:value={form.alignment}
              ><option value="centered">Centered</option><option value="trailing"
                >Trailing / causal</option
              ></select
            ></label
          ><label
            >Minimum eligible samples<input
              type="number"
              min="1"
              step="1"
              bind:value={form.minimum}
            /></label
          ><label
            >Maximum source gap (seconds)<input
              type="number"
              min="0.000000001"
              step="any"
              bind:value={form.gap}
            /></label
          >
        </div>{/if}
      {#if form.smoothing === 'lowpass'}<p class="notice">
          This is a causal, time-aware first-order low-pass filter. Larger time constants smooth
          more strongly. The first query reads earlier source history to initialize the filter;
          warm-up and gap resets remain visible in output diagnostics.
        </p>
        <div class="fields">
          <label
            >Time constant (seconds)<input
              type="number"
              min="0.000000001"
              step="any"
              bind:value={form.constant}
            /></label
          ><label
            >Reset after source gap (seconds)<input
              type="number"
              min="0.000000001"
              step="any"
              bind:value={form.gap}
            /></label
          ><label
            >Warm-up duration (seconds)<input
              type="number"
              min="0"
              step="any"
              bind:value={form.warmup}
            /></label
          >
        </div>{/if}
      <p class="muted">
        Filters act at source timestamps before interpolation. They do not synchronize system time
        to GPS.
      </p>
    </fieldset>{/if}
  <fieldset>
    <legend>{numbered ? '3. ' : ''}Evaluate requested times</legend>
    <label
      >Output evaluation<select bind:value={form.evaluation}
        ><option value="interpolation">Interpolate at requested times</option><option
          value="aggregation">Aggregate a window around each time</option
        ></select
      ></label
    >
    {#if form.evaluation === 'aggregation'}
      <p class="notice">
        Aggregation is sample-weighted and requires Regular series query mode. It summarizes
        filtered source observations within each time window; it is not interpolation. Bins include
        their start and exclude their end, so adjacent bins do not count a boundary sample twice.
      </p>
      <div class="fields">
        <label
          >Aggregation method<select bind:value={form.aggregation}
            ><option value="mean">Mean</option><option value="median">Median</option><option
              value="min">Minimum</option
            ><option value="max">Maximum</option></select
          ></label
        ><label
          >Aggregation window (seconds)<input
            type="number"
            min="0.000000001"
            step="any"
            bind:value={form.aggregationWindow}
          /></label
        ><label
          >Aggregation alignment<select bind:value={form.aggregationAlignment}
            ><option value="centered">Centered</option><option value="trailing"
              >Trailing / causal</option
            ></select
          ></label
        ><label
          >Minimum aggregation samples<input
            type="number"
            min="1"
            step="1"
            bind:value={form.aggregationMinimum}
          /></label
        >
      </div>
    {:else}
      <label
        >Interpolation method<select bind:value={form.interpolation}
          ><option value="inherit">Use historical archive policy</option><option value="none"
            >Exact observations only</option
          ><option value="nearest">Nearest observation</option><option value="previous"
            >Previous observation / hold</option
          ><option value="linear">Linear</option><option value="circular_linear"
            >Circular linear</option
          ></select
        ></label
      >
      {#if !['inherit', 'none'].includes(form.interpolation)}<label
          >{form.interpolation === 'nearest'
            ? 'Maximum distance (seconds)'
            : form.interpolation === 'previous'
              ? 'Maximum age (seconds)'
              : 'Maximum bracket gap (seconds)'}<input
            type="number"
            min="0"
            step="any"
            bind:value={form.limit}
          /></label
        >{/if}
      {#if form.interpolation === 'circular_linear'}<label
          >Circular period<input
            type="number"
            min="0.000000001"
            step="any"
            bind:value={form.period}
          /></label
        >{/if}
      <p class="muted">
        Nearest and previous require an explicit tolerance. Exact observations only can produce
        missing values on a regular grid.
      </p>{/if}
  </fieldset>
</div>

<style>
  label {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    margin: 0.6rem 0;
  }
  input,
  select {
    width: 100%;
    box-sizing: border-box;
  }
  input[type='checkbox'] {
    width: auto;
  }
  .fields {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 0.75rem;
    align-items: end;
  }
  .eligible {
    display: flex;
    gap: 0.6rem 1rem;
    flex-wrap: wrap;
  }
  .eligible label {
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
</style>
