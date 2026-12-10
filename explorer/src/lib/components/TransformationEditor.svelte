<script lang="ts">
  import { onDestroy } from 'svelte';
  import { api } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import type { Channel, TransformationFormula, TransformationStep } from '$lib/types';

  let {
    archiveId,
    channels,
    preferredStream,
    rawChannels = [],
    steps,
    onchange
  }: {
    archiveId: string;
    channels: Channel[];
    preferredStream?: string;
    rawChannels?: string[];
    steps: TransformationStep[];
    onchange: (value: TransformationStep[]) => void;
  } = $props();

  let formulas = $state<TransformationFormula[] | null>(null);
  let notice = $state('');
  let loading = $state(false);
  let editing = $state<number | null>(null);
  let draft = $state<TransformationStep | null>(null);
  let parameterText = $state<Record<string, string>>({});
  let evidenceText = $state<Record<string, string>>({});
  let declaredUnits = $state<Record<string, string>>({});
  let constantText = $state<Record<string, string>>({});
  let filterMin = $state<number>();
  let filterMax = $state<number>();
  let rangeEnabled = $state(false);
  let request: AbortController | undefined;
  let numericChannels = $derived(channels.filter((c) => /^(?:float|u?int)\d+$/.test(c.value_type)));
  let streams = $derived([...new Set(numericChannels.map((c) => c.stream_key))]);
  let formula = $derived(findFormula(draft));
  let choices = $derived.by(() => {
    if (!draft) return [];
    const earlier = steps.slice(0, editing ?? steps.length);
    return [
      ...numericChannels
        .filter((c) => c.stream_key === draft?.stream)
        .map((c) => ({
          key: c.key,
          quantity:
            (draft?.stage === 'transform' || rawChannels.includes(c.key)) && c.calibration
              ? null
              : c.standard_name,
          units:
            draft?.stage === 'transform' || rawChannels.includes(c.key)
              ? (c.calibration?.input_units ?? c.units)
              : c.units
        })),
      ...earlier
        .filter(
          (step) =>
            step.stream === draft?.stream &&
            (draft?.stage === 'derived' || step.stage === 'transform')
        )
        .map((step) => ({
          key: step.output,
          quantity: findFormula(step)?.output_quantity ?? step.output_quantity,
          units: step.output_units ?? findFormula(step)?.output_units
        }))
    ];
  });

  function findFormula(step: TransformationStep | null) {
    return formulas?.find(
      (definition) => definition.id === step?.formula && definition.version === step.version
    );
  }

  async function load() {
    if (loading) return;
    request = new AbortController();
    loading = true;
    notice = '';
    try {
      formulas = (await api.transformations(archiveId, request.signal)).formulas;
    } catch (error) {
      if (!request.signal.aborted) notice = errorMessage(error);
    } finally {
      loading = false;
    }
  }
  onDestroy(() => request?.abort());

  function begin(index: number | null) {
    editing = index;
    const existing = index === null ? undefined : steps[index];
    const first = formulas?.find((item) => item.available !== false);
    if (!existing && (!first || !streams.length)) return;
    draft = existing
      ? structuredClone($state.snapshot(existing))
      : {
          formula: first!.id,
          version: first!.version,
          stage: first!.stage ?? 'transform',
          stream:
            preferredStream && streams.includes(preferredStream) ? preferredStream : streams[0],
          inputs: {},
          output: '',
          parameters: {}
        };
    parameterText = Object.fromEntries(
      Object.entries(draft.parameters).map(([key, value]) => [
        key,
        Array.isArray(value) ? value.join(', ') : String(value)
      ])
    );
    if (draft.formula === 'affine' && Array.isArray(draft.parameters.coefficients)) {
      const [slope, intercept] = draft.parameters.coefficients;
      parameterText = { slope: String(slope), intercept: String(intercept) };
    }
    evidenceText = Object.fromEntries(
      Object.entries(draft.input_declarations ?? {}).map(([port, declaration]) => [
        port,
        declaration.evidence
      ])
    );
    declaredUnits = Object.fromEntries(
      Object.entries(draft.input_declarations ?? {}).map(([port, declaration]) => [
        port,
        declaration.units ?? ''
      ])
    );
    constantText = Object.fromEntries(
      Object.entries(draft.constants ?? {}).map(([key, value]) => [key, String(value)])
    );
    filterMin = draft.filter_range?.[0];
    filterMax = draft.filter_range?.[1];
    rangeEnabled = !!draft.filter_range;
    notice = '';
  }

  function selectFormula(value: string) {
    if (!draft) return;
    const chosen = formulas?.find((item) => `${item.id}@${item.version}` === value);
    if (!chosen) return;
    draft = {
      ...draft,
      formula: chosen.id,
      version: chosen.version,
      stage: chosen.stage ?? draft.stage,
      inputs: {},
      output_units: undefined,
      output_quantity: undefined,
      input_declarations: undefined,
      parameters: {},
      constants: {}
    };
    parameterText = {};
    constantText = {};
    evidenceText = {};
    declaredUnits = {};
  }

  function apply() {
    if (!draft || !formula) return;
    try {
      const output = draft.output.trim();
      if (
        !/^[A-Za-z0-9][\w.-]*$/.test(output) ||
        output.includes('..') ||
        output.length > 200 ||
        channels.some((c) => c.key === output) ||
        steps.some((step, i) => i !== editing && step.output === output)
      )
        throw new Error(
          'Enter a unique output key using letters, digits, dots, hyphens, or underscores.'
        );
      const parameters: TransformationStep['parameters'] = {};
      if (formula.id === 'affine') {
        const [slope, intercept] = ['slope', 'intercept'].map((key) => {
          const text = parameterText[key]?.trim();
          if (!text || !Number.isFinite(Number(text))) throw new Error(`Enter a finite ${key}.`);
          return Number(text);
        });
        parameters.coefficients = [slope, intercept];
      }
      for (const key of formula.id === 'affine' ? [] : formula.parameters) {
        const value = (parameterText[key] ?? '').trim();
        if (!value) throw new Error(`Enter a value for ${key}.`);
        if (key === 'coefficients') {
          const pieces = value.split(',').map((piece) => piece.trim());
          if (pieces.some((piece) => !piece || !Number.isFinite(Number(piece))))
            throw new Error('Enter coefficients as comma-separated numbers.');
          parameters[key] = pieces.map(Number);
        } else {
          const number = Number(value);
          if (!Number.isFinite(number)) throw new Error(`Enter a finite number for ${key}.`);
          parameters[key] = number;
        }
      }
      const inputs: TransformationStep['inputs'] = {},
        constants: Record<string, number> = {};
      const declarations: NonNullable<TransformationStep['input_declarations']> = {};
      for (const port of Object.keys(formula.inputs)) {
        const bound = draft.inputs[port];
        const constant = constantText[port]?.trim();
        const choice = choices.find((c) => c.key === bound);
        if (bound && choice) {
          inputs[port] = bound;
          const quantity = formula.input_quantities?.[port];
          if (quantity && (!choice.quantity || !choice.units)) {
            const evidence = evidenceText[port]?.trim();
            const units = declaredUnits[port]?.trim();
            if (!evidence || (!choice.units && !units)) {
              throw new Error(
                `Document the quantity and units for ${port} before using this field.`
              );
            }
            declarations[port] = {
              quantity,
              evidence,
              ...(units && !choice.units ? { units } : {})
            };
          }
        } else if (constant && Number.isFinite(Number(constant)))
          constants[port] = Number(constant);
        else throw new Error(`Choose a field or enter a finite constant for ${port}.`);
      }
      if (!Object.keys(inputs).length)
        throw new Error('Bind at least one input to a field from the record.');
      if (formula.output_units === '*' && !draft.output_units?.trim())
        throw new Error('Enter the output units.');
      if (
        rangeEnabled &&
        draft.stage === 'transform' &&
        (filterMin === undefined || filterMax === undefined || filterMin > filterMax)
      )
        throw new Error('Enter minimum and maximum filter values in order.');
      const value: TransformationStep = {
        formula: formula.id,
        version: formula.version,
        stage: draft.stage,
        stream: draft.stream,
        output,
        ...(draft.output_units?.trim() ? { output_units: draft.output_units.trim() } : {}),
        inputs,
        parameters,
        ...(draft.output_quantity?.trim() ? { output_quantity: draft.output_quantity.trim() } : {}),
        ...(Object.keys(declarations).length ? { input_declarations: declarations } : {}),
        ...(Object.keys(constants).length ? { constants } : {}),
        ...(rangeEnabled &&
        draft.stage === 'transform' &&
        filterMin !== undefined &&
        filterMax !== undefined
          ? { filter_range: [filterMin, filterMax] }
          : {})
      };
      const next = [...steps];
      if (editing === null) next.push(value);
      else next[editing] = value;
      onchange(next);
      close();
    } catch (error) {
      notice = errorMessage(error);
    }
  }
  function close() {
    draft = null;
    editing = null;
    notice = '';
  }
</script>

<details
  class="transformation-editor"
  ontoggle={(event) => {
    if (event.currentTarget.open && !formulas) void load();
  }}
>
  <summary>Scientific transformations {steps.length ? `(${steps.length})` : ''}</summary>
  <p>
    Conversions run before filtering and smoothing. Derived calculations use the smoothed values at
    each source record before interpolation.
  </p>
  {#if steps.length}
    <ol>
      {#each steps as step, i (step.output)}
        <li>
          <div>
            <strong>{step.output}</strong>
            <small
              >{step.stage === 'transform' ? 'Before filtering' : 'After smoothing'} · {step.formula}
              v{step.version} · {step.stream}</small
            >
          </div>
          <div class="step-actions">
            <button
              type="button"
              class="button"
              disabled={!formulas || !!draft}
              onclick={() => begin(i)}>Edit</button
            >
            <button
              type="button"
              class="button"
              disabled={i === 0 || !!draft}
              aria-label={`Move ${step.output} earlier`}
              onclick={() => {
                const next = [...steps];
                [next[i - 1], next[i]] = [next[i], next[i - 1]];
                onchange(next);
              }}>Move earlier</button
            >
            <button
              type="button"
              class="button"
              disabled={!!draft}
              onclick={() => onchange(steps.filter((_, index) => index !== i))}>Remove</button
            >
          </div>
        </li>
      {/each}
    </ol>
  {/if}
  {#if loading}<p role="status">Loading available formulas…</p>{/if}
  {#if notice}<p role="alert" class="notice error">{notice}</p>{/if}
  {#if !formulas && !loading && notice}<button type="button" class="button" onclick={load}
      >Retry loading formulas</button
    >{/if}
  {#if formulas && !draft}
    <button
      type="button"
      class="button"
      disabled={!streams.length || !formulas.some((item) => item.available !== false)}
      onclick={() => begin(null)}>Add transformation</button
    >
  {/if}
  {#if draft}
    <fieldset>
      <legend>{editing === null ? 'New transformation' : 'Edit transformation'}</legend>
      <div class="recipe-fields">
        <label
          >Source stream <select
            bind:value={draft.stream}
            onchange={() => {
              if (draft) draft.inputs = {};
            }}
          >
            {#each streams as stream (stream)}<option value={stream}>{stream}</option>{/each}
          </select></label
        >
        <label
          >Formula <select
            value={`${draft.formula}@${draft.version}`}
            onchange={(event) => selectFormula(event.currentTarget.value)}
          >
            {#each formulas ?? [] as item (`${item.id}@${item.version}`)}
              <option value={`${item.id}@${item.version}`} disabled={item.available === false}
                >{item.name ?? item.id.replaceAll('_', ' ')} · v{item.version}{item.available ===
                false
                  ? ' (unavailable)'
                  : ''}</option
              >
            {/each}
          </select></label
        >
        <label
          >Calculation stage <select bind:value={draft.stage}>
            <option value="transform">Before filtering</option><option value="derived"
              >After smoothing</option
            >
          </select></label
        >
        <label
          >Output key <input
            bind:value={draft.output}
            placeholder="ctd.derived_density"
            maxlength="200"
          /></label
        >
      </div>
      {#if formula}
        {#if formula.description}<p>{formula.description}</p>{/if}
        {#if formula.reference}<a href={formula.reference} target="_blank" rel="noreferrer"
            >Formula reference ↗</a
          >{/if}
        {#if formula.output_units === '*'}<label
            >Output units <input bind:value={draft.output_units} /></label
          >
        {:else}<p>Output units: <strong>{formula.output_units}</strong></p>{/if}
        {#if !formula.output_quantity}
          <label
            >Output quantity identifier <input
              bind:value={draft.output_quantity}
              placeholder="e.g. sea_water_temperature"
            /></label
          >
        {/if}
        {#each Object.entries(formula.inputs) as [port, unit] (port)}
          {@const choice = choices.find((c) => c.key === draft?.inputs[port])}
          <div class="recipe-fields">
            <label
              >{port} field{unit === '*' ? '' : ` (${unit})`}
              <select bind:value={draft.inputs[port]}>
                <option value="">Use a declared constant</option>
                {#each choices as choice (choice.key)}<option value={choice.key}
                    >{choice.key} · {choice.units ?? 'units unknown'}</option
                  >{/each}
              </select>
            </label>
            {#if !draft.inputs[port]}<label
                >{port} constant
                <input inputmode="decimal" bind:value={constantText[port]} /></label
              >{:else if choice && formula.input_quantities?.[port] && (!choice.quantity || !choice.units)}
              {#if !choice.units}<label
                  >Documented units for {port}<input
                    bind:value={declaredUnits[port]}
                    placeholder={unit}
                  /></label
                >{/if}
              <label
                >Evidence for {port} as {formula.input_quantities[port]}<input
                  bind:value={evidenceText[port]}
                  placeholder="Calibration sheet or deployment record"
                /></label
              >
            {/if}
          </div>
        {/each}
        {#if formula.id === 'affine'}
          <div class="recipe-fields">
            <label>Slope <input inputmode="decimal" bind:value={parameterText.slope} /></label>
            <label
              >Intercept <input inputmode="decimal" bind:value={parameterText.intercept} /></label
            >
          </div>
          <p>
            Output = {parameterText.slope?.trim() || 'slope'} × input + ({parameterText.intercept?.trim() ||
              'intercept'})
          </p>
        {/if}
        {#each formula.id === 'affine' ? [] : formula.parameters as key (key)}
          <label
            >{key}
            <input
              bind:value={parameterText[key]}
              placeholder={key === 'coefficients'
                ? 'Constant term first, comma separated'
                : undefined}
            /></label
          >
        {/each}
        {#if draft.stage === 'transform'}
          <label class="check"
            ><input type="checkbox" bind:checked={rangeEnabled} />Filter transformed values by range</label
          >
          {#if rangeEnabled}<div class="recipe-fields">
              <label>Filter minimum <input type="number" step="any" bind:value={filterMin} /></label
              >
              <label>Filter maximum <input type="number" step="any" bind:value={filterMax} /></label
              >
            </div>{/if}
        {/if}
      {:else}<p class="notice">Select an available formula version to edit this step.</p>{/if}
      <div class="step-actions">
        <button type="button" class="button" disabled={!formula} onclick={apply}
          >Keep step in draft</button
        >
        <button type="button" class="button" onclick={close}>Cancel step edit</button>
      </div>
    </fieldset>
  {/if}
</details>

<style>
  .transformation-editor {
    margin-block: 1rem;
  }
  .transformation-editor > summary {
    cursor: pointer;
    font-weight: 600;
  }
  .recipe-fields {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(14rem, 100%), 1fr));
    gap: 0.75rem;
  }
  .step-actions {
    display: flex;
    gap: 0.5rem;
    flex-wrap: wrap;
    margin-block: 0.5rem;
  }
  li small {
    display: block;
  }
  label {
    display: grid;
    gap: 0.25rem;
  }
  label.check {
    display: flex;
    align-items: center;
  }
</style>
