<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api';
  import { errorMessage } from '$lib/format';
  import { automaticSources } from '$lib/source-tree';
  import SourceBrowser from './SourceBrowser.svelte';
  import LogTypeTabs from './LogTypeTabs.svelte';
  import { logTypeLabel } from '$lib/log-types';
  import type {
    Candidate,
    ConfigurationProbe,
    ConfigurationStream,
    ConfigurationDraft,
    ConfigurationPreview,
    SourceMapping
  } from '$lib/types';
  let {
    open = $bindable(false),
    sources,
    missing = false,
    truncated = false,
    oncreated
  }: {
    open?: boolean;
    sources: Candidate[];
    missing?: boolean;
    truncated?: boolean;
    oncreated: (candidate: Candidate, mappings: SourceMapping[]) => Promise<void>;
  } = $props();
  let initialized = $state(false),
    selected = $state<string[]>([]),
    probe = $state<ConfigurationProbe | null>(null),
    preview = $state<ConfigurationPreview | null>(null),
    probedSources = $state(''),
    analyzing = $state(false),
    validating = $state(false),
    saving = $state(false),
    error = $state(''),
    saved = $state('');
  let activeType = $state('shared');
  let includedStreams = $derived(
    probe?.streams.filter(
      (stream) => stream.parser_type !== 'unsupported' && stream.fields.some((field) => field.included)
    ) ?? []
  );
  let skippedFiles = $derived(
    probe?.streams.reduce(
      (count, stream) =>
        stream.parser_type !== 'unsupported' && !includedStreams.includes(stream)
          ? count + (stream.sources?.length ?? 1)
          : count,
      0
    ) ?? 0
  );
  let typeTabs = $derived([
    {
      id: 'shared',
      label: 'Deployment & shared settings',
      detail: `${selected.length} source files`
    },
    ...(probe?.streams ?? []).map((stream) => ({
      id: 'source:' + stream.source,
      label:
        (stream.group_label ?? logTypeLabel(stream.instrument_key)) +
        ((probe?.streams.filter((other) => other.group_label === stream.group_label).length ?? 0) >
        1
          ? ` · ${stream.source.split('/').at(-1)}`
          : ''),
      detail:
        stream.parser_type === 'unsupported'
          ? 'Unsupported format'
          : !includedStreams.includes(stream)
            ? 'Skipped · no channels selected'
            : requiredChoices.includes(stream)
              ? 'Clock choice needed'
              : `${stream.sources?.length ?? 1} files · ${stream.fields.filter((field) => field.included).length} channels`,
      attention: stream.parser_type === 'unsupported' || requiredChoices.includes(stream)
    }))
  ]);
  let deployment = $state(''),
    lastSuggestedDeployment = $state(''),
    platform = $state('Unknown platform'),
    filename = $state('instruments.toml'),
    previewFingerprint = $state(''),
    bulkTime = $state(''),
    inspectionRevision = $state(0),
    probeGeneration = 0,
    previewGeneration = 0;
  let selectionKey = $derived(JSON.stringify([...selected].sort()));
  let probeCurrent = $derived(probe !== null && probedSources === selectionKey);
  let draft = $derived<ConfigurationDraft>({
    deployment_name: deployment,
    platform_name: platform,
    filename,
    streams: probe?.streams ?? []
  });
  let fingerprint = $derived(JSON.stringify(draft));
  let unsupported = $derived(
    probe?.streams.filter((stream) => stream.parser_type === 'unsupported') ?? []
  );
  let requiredChoices = $derived(
    includedStreams.filter(
      (stream) =>
        stream.timestamp_field &&
        (stream.timestamp_format === 'none' ||
          (stream.timestamp_format === 'unix' && !stream.timestamp_unit) ||
          (stream.timestamp_format === 'labview' && stream.timestamp_utc_offset_seconds == null))
    )
  );
  let previewWarnings = $derived([
    ...new Set([...(preview?.warnings ?? []), ...(preview?.validation.warnings ?? [])])
  ]);
  let previewCurrent = $derived(
    probeCurrent &&
      preview !== null &&
      previewFingerprint === fingerprint &&
      !validating &&
      !analyzing
  );
  $effect(() => {
    if (missing && !initialized && sources.length) {
      selected = automaticSources(sources);
      open = true;
      initialized = true;
    }
  });
  function mergeChoices(
    previous: ConfigurationStream[],
    next: ConfigurationStream[]
  ): ConfigurationStream[] {
    return next.map((stream) => {
      const old = previous.find(
        (item) =>
          item.stream_key === stream.stream_key &&
          item.parser_type === stream.parser_type &&
          JSON.stringify(item.fields.map((f) => f.name)) ===
            JSON.stringify(stream.fields.map((f) => f.name))
      );
      if (!old) return stream;
      return {
        ...stream,
        timestamp_field: old.timestamp_field,
        timestamp_format: old.timestamp_format,
        timestamp_unit: old.timestamp_unit,
        timestamp_utc_offset_seconds: old.timestamp_utc_offset_seconds,
        timestamp_basis: old.timestamp_basis,
        manufacturer: old.manufacturer,
        model: old.model,
        serial_number: old.serial_number,
        role: old.role,
        missing_values: old.missing_values,
        fields: stream.fields.map((field, index) => ({
          ...field,
          units: old.fields[index].units,
          included: old.fields[index].included
        }))
      };
    });
  }
  $effect(() => {
    const force = inspectionRevision;
    const key = selectionKey,
      isOpen = open;
    if (!isOpen) return;
    if (!selected.length) {
      probe = null;
      preview = null;
      analyzing = false;
      error = '';
      return;
    }
    if (selected.length > 1000) {
      probe = null;
      preview = null;
      analyzing = false;
      error = 'Select at most 1,000 source files per configuration.';
      return;
    }
    if (untrack(() => probedSources === key && probe !== null) && force === 0) return;
    const paths = [...selected].sort(),
      previous = untrack(() => probe?.streams ?? []),
      previousFilename = untrack(() => probe?.suggested_filename ?? 'instruments.toml'),
      controller = new AbortController(),
      generation = ++probeGeneration;
    analyzing = true;
    preview = null;
    error = '';
    saved = '';
    const timer = setTimeout(async () => {
      try {
        const next = await api.probeConfiguration(paths, controller.signal);
        if (controller.signal.aborted || generation !== probeGeneration) return;
        next.streams = mergeChoices(previous, next.streams);
        probe = next;
        if (
          activeType !== 'shared' &&
          !next.streams.some((stream) => 'source:' + stream.source === activeType)
        )
          activeType = 'shared';
        probedSources = key;
        const suggestedName =
          next.suggested_deployment_name ??
          (paths[0]?.includes('/') ? paths[0].split('/')[0] : paths[0]?.replace(/\.[^.]+$/, '')) ??
          'New deployment';
        if (!deployment || deployment === lastSuggestedDeployment) deployment = suggestedName;
        lastSuggestedDeployment = suggestedName;
        if (next.suggested_platform_name && platform === 'Unknown platform')
          platform = next.suggested_platform_name;
        if (!filename || filename === previousFilename) filename = next.suggested_filename;
      } catch (e) {
        if (!controller.signal.aborted && generation === probeGeneration) error = errorMessage(e);
      } finally {
        if (!controller.signal.aborted && generation === probeGeneration) analyzing = false;
      }
    }, 400);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  });
  $effect(() => {
    const key = fingerprint,
      current = probeCurrent,
      included = includedStreams.length,
      pending = requiredChoices.length,
      bad = unsupported.length,
      isOpen = open,
      waiting = analyzing;
    if (!isOpen || !current || !included || pending || bad || waiting) {
      preview = null;
      validating = false;
      return;
    }
    const snapshot = JSON.parse(key) as ConfigurationDraft,
      controller = new AbortController(),
      generation = ++previewGeneration;
    preview = null;
    error = '';
    validating = true;
    const timer = setTimeout(async () => {
      try {
        const next = await api.previewConfiguration(snapshot, controller.signal);
        if (controller.signal.aborted || generation !== previewGeneration) return;
        preview = next;
        previewFingerprint = key;
      } catch (e) {
        if (!controller.signal.aborted && generation === previewGeneration) error = errorMessage(e);
      } finally {
        if (!controller.signal.aborted && generation === previewGeneration) validating = false;
      }
    }, 450);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  });
  function setMissingToken(stream: ConfigurationStream, token: string, enabled: boolean) {
    const values = stream.missing_values ?? ['', 'NA', 'NaN'];
    stream.missing_values = enabled
      ? [...new Set([...values, token])]
      : values.filter((value) => value !== token);
  }
  function setTime(stream: ConfigurationStream, value: string) {
    if (value === 'unknown') {
      stream.timestamp_field = null;
      stream.timestamp_format = 'none';
      stream.timestamp_unit = null;
      stream.timestamp_utc_offset_seconds = null;
      return;
    }
    stream.timestamp_format = value as ConfigurationStream['timestamp_format'];
    if (value !== 'unix') stream.timestamp_unit = null;
    if (value !== 'labview') stream.timestamp_utc_offset_seconds = null;
  }
  function applyTime() {
    for (const stream of includedStreams) {
      if (!stream.timestamp_field) continue;
      if (bulkTime === 'unknown') setTime(stream, 'unknown');
      else if (bulkTime === 'labview-utc') {
        setTime(stream, 'labview');
        stream.timestamp_utc_offset_seconds = 0;
      } else if (bulkTime.startsWith('unix-')) {
        setTime(stream, 'unix');
        stream.timestamp_unit = bulkTime.slice(5) as ConfigurationStream['timestamp_unit'];
      } else if (bulkTime === 'iso8601') setTime(stream, 'iso8601');
    }
  }
  async function save() {
    if (!previewCurrent || !preview?.validation.valid) return;
    saving = true;
    error = '';
    try {
      const candidate = await api.saveConfiguration({
        filename,
        toml: preview.toml,
        digest: preview.digest,
        sources: preview.mappings
      });
      await oncreated(candidate, preview.mappings);
      saved = candidate.path;
      open = false;
      probe = null;
      preview = null;
      selected = [];
    } catch (e) {
      error = errorMessage(e);
    } finally {
      saving = false;
    }
  }
</script>

<section class="configuration-builder" aria-label="Configuration setup">
  <div class="section-heading">
    <div>
      <h3>Create instrument configuration</h3>
      <p class="muted">
        Select folders or files. Explorer drafts the configuration automatically and asks for
        unresolved choices.
      </p>
    </div>
    <button type="button" class="button" aria-expanded={open} onclick={() => (open = !open)}
      >{open ? 'Close setup' : 'Create configuration'}</button
    >
  </div>
  {#if missing && !saved}<div class="notice">
      <strong>No instrument configuration found.</strong>
      <p>
        Choose the source deployment below. One clear deployment folder is selected automatically.
      </p>
    </div>{/if}
  {#if saved}<p class="notice" role="status">
      Created {saved}. The configuration and all source mappings are selected for import below.
    </p>{/if}
  {#if open}
    <SourceBrowser {sources} {truncated} bind:selected disabled={saving} />
    {#if error}<p class="notice error" role="alert">
        {error}{#if selected.length && !analyzing}<button
            type="button"
            onclick={() => (inspectionRevision += 1)}>Retry inspection</button
          >{/if}
      </p>{/if}
    {#if analyzing}<p class="notice" role="status">
        Inspecting {selected.length} files and identifying compatible streams…
      </p>{:else if !selected.length}<p class="config-help">
        Select a folder or use Select all files to generate a draft.
      </p>{/if}
    {#if probe && probeCurrent}
      <div class="configuration-summary">
        <div>
          <span class="eyebrow">AUTOMATIC CONFIGURATION DRAFT</span>
          <h3>
            {selected.length} selected files · {includedStreams.length} record {includedStreams.length ===
            1
              ? 'stream'
              : 'streams'}
            {#if skippedFiles} · {skippedFiles} skipped{/if}
          </h3>
          <p class="muted">
            Compatible files in the same instrument folder share one stream. Folder names suggest
            labels; hardware identity remains provisional.
          </p>
        </div>
        <span
          class="status-badge"
          class:danger={requiredChoices.length > 0 || unsupported.length > 0}
          >{unsupported.length
            ? `${unsupported.length} unsupported groups`
            : !includedStreams.length
              ? 'No channels selected'
              : requiredChoices.length
                ? `${requiredChoices.length} time choices needed`
                : validating
                  ? 'Validating…'
                  : preview?.validation.valid
                    ? '✓ Ready to create'
                    : 'Draft ready'}</span
        >
      </div>
      {#if unsupported.length}<div class="notice warning">
          <strong>Some files need a documented parser.</strong>
          <p>
            Automatic creation supports CSV and JSONL. Exclude the unsupported files to continue;
            selected files are never silently ignored.
          </p>
          <button
            type="button"
            class="text-button"
            onclick={() => {
              const excluded = new Set(unsupported.flatMap((s) => s.sources ?? [s.source]));
              selected = selected.filter((path) => !excluded.has(path));
            }}>Exclude unsupported files</button
          >
        </div>{/if}
      <fieldset disabled={saving || analyzing}>
        <legend>Log type configuration</legend>
        <LogTypeTabs
          id="configuration-log-types"
          label="Source log types"
          items={typeTabs}
          bind:value={activeType}
        >
          {#if activeType === 'shared'}
            <h4>Deployment and shared settings</h4>
            <div class="config-basics">
              <label
                >Deployment name<input bind:value={deployment} required maxlength="200" /></label
              ><label>Platform name<input bind:value={platform} required maxlength="200" /></label
              ><label>Configuration filename<input bind:value={filename} required /></label>
            </div>
            {#if includedStreams.filter((s) => s.timestamp_field).length > 1}<div class="bulk-time">
                <label
                  >Time interpretation for selected streams<select bind:value={bulkTime}
                    ><option value="">Choose an explicit clock interpretation</option><option
                      value="iso8601">ISO 8601 with explicit timezone</option
                    ><option value="unix-s">Unix seconds since 1970 UTC</option><option
                      value="unix-ms">Unix milliseconds since 1970 UTC</option
                    ><option value="unix-us">Unix microseconds since 1970 UTC</option><option
                      value="unix-ns">Unix nanoseconds since 1970 UTC</option
                    ><option value="labview-utc">LabVIEW seconds since 1904 UTC</option><option
                      value="unknown">Keep event times unknown</option
                    ></select
                  ></label
                ><button type="button" class="button" disabled={!bulkTime} onclick={applyTime}
                  >Apply to timestamp fields</button
                >
              </div>{/if}
            <p class="config-help">
              Numeric epochs and clock offsets require your choice. Units explicitly written in
              source headers are retained as source evidence. Calibration, scientific QC thresholds,
              and interpolation are left unconfigured.
            </p>
            <p class="config-help">
              Shared values belong to the deployment. Open a log-type tab to review its fields,
              units, framing, and clock. Clock copying is explicit and replaces the interpretation
              on all timestamp-bearing streams; it does not copy sensor identity or units.
            </p>
            <div class="source-type-overview" aria-label="Log type readiness">
              {#each typeTabs.slice(1) as tab (tab.id)}<button
                  type="button"
                  class="button"
                  onclick={() => (activeType = tab.id)}>{tab.label} · {tab.detail}</button
                >{/each}
            </div>
          {/if}
          {#each probe.streams as stream, index (stream.source)}
            {#if activeType === 'source:' + stream.source}
              <section class="config-stream">
                <div class="section-heading">
                  <div>
                    <h4>{stream.group_label ?? stream.source}</h4>
                    <p class="config-help">
                      {stream.sources?.length ?? 1} files · {stream.parser_type} · {stream.fields.filter(
                        (f) => f.included
                      ).length} channels
                    </p>
                    {#if stream.parser_type !== 'unsupported' && !includedStreams.includes(stream)}
                      <p class="config-help">Skipped for import. Select a channel to include this log type.</p>
                    {/if}
                  </div>
                  <span class="mono muted">{stream.stream_key}</span>
                </div>
                {#if stream.parser_type !== 'unsupported'}
                  <div class="config-basics">
                    <label
                      >Timestamp field {index + 1}<select
                        bind:value={stream.timestamp_field}
                        onchange={() => {
                          const field = stream.fields.find(
                            (f) => f.name === stream.timestamp_field
                          );
                          if (field) field.included = false;
                          if (!stream.timestamp_field) setTime(stream, 'unknown');
                        }}
                        ><option value={null}>Unknown / no internal timestamp</option
                        >{#each stream.fields as field (field.name)}<option value={field.name}
                            >{field.path ?? field.name}</option
                          >{/each}</select
                      ></label
                    ><label
                      >Timestamp interpretation {index + 1}<select
                        value={stream.timestamp_field ? stream.timestamp_format : 'unknown'}
                        onchange={(event) => setTime(stream, event.currentTarget.value)}
                        ><option value="none">Choose timestamp interpretation</option><option
                          value="iso8601">ISO 8601 · explicit timezone</option
                        ><option value="unix">Unix epoch · explicit unit</option><option
                          value="labview">LabVIEW epoch · explicit UTC offset</option
                        ><option value="unknown">Keep event time unknown</option></select
                      ></label
                    >{#if stream.timestamp_format === 'unix'}<label
                        >Unix time unit {index + 1}<select bind:value={stream.timestamp_unit}
                          ><option value={null}>Choose the source unit</option><option value="s"
                            >Seconds</option
                          ><option value="ms">Milliseconds</option><option value="us"
                            >Microseconds</option
                          ><option value="ns">Nanoseconds</option></select
                        ></label
                      >{/if}{#if stream.timestamp_format === 'labview'}<label
                        >LabVIEW UTC offset seconds {index + 1}<input
                          type="number"
                          min="-86400"
                          max="86400"
                          bind:value={stream.timestamp_utc_offset_seconds}
                          placeholder="Explicit offset required"
                        /></label
                      >{/if}
                  </div>
                  {#if !stream.timestamp_field}<p class="config-help">
                      Event time remains unknown. Records are retained; ordinary time plots need an
                      event-time interpretation.
                    </p>{/if}
                  <details class="config-advanced" open>
                    <summary
                      >Review fields, units and framing · {stream.fields.length} fields</summary
                    >
                    <div class="config-basics">
                      <label
                        >Instrument key {index + 1}<input
                          bind:value={stream.instrument_key}
                        /></label
                      ><label>Stream key {index + 1}<input bind:value={stream.stream_key} /></label>
                    </div>
                    <div class="config-basics">
                      {#if stream.parser_type === 'csv'}<label
                          >CSV delimiter {index + 1}<select bind:value={stream.delimiter}
                            ><option value=",">Comma</option><option value=";">Semicolon</option
                            ><option value="&#9;">Tab</option><option value="|">Pipe</option
                            ></select
                          ></label
                        ><label class="check-label"
                          ><input type="checkbox" bind:checked={stream.has_header} />Source has a
                          header {index + 1}</label
                        >{/if}
                    </div>
                    <div class="notice">
                      <strong>Missing-value interpretation</strong>
                      <p>
                        These tokens apply to every field, including text codes. Deselect “NA” when
                        it is a real code, such as a region identifier.
                      </p>
                      <div class="missing-token-controls">
                        {#each ['', 'NA', 'NaN'] as token (token)}<label class="check-label"
                            ><input
                              type="checkbox"
                              checked={stream.missing_values?.includes(token) ?? true}
                              onchange={(event) =>
                                setMissingToken(stream, token, event.currentTarget.checked)}
                            />Treat {token || 'empty strings'} as missing {index + 1}</label
                          >{/each}
                      </div>
                    </div>
                    <details>
                      <summary>Instrument identity and clock provenance</summary>
                      <div class="config-basics">
                        <label
                          >Role {index + 1}<input
                            bind:value={stream.role}
                            placeholder="unclassified"
                          /></label
                        ><label
                          >Manufacturer {index + 1}<input
                            bind:value={stream.manufacturer}
                            placeholder="Unknown"
                          /></label
                        ><label
                          >Model {index + 1}<input
                            bind:value={stream.model}
                            placeholder="Unknown"
                          /></label
                        ><label
                          >Serial number {index + 1}<input
                            bind:value={stream.serial_number}
                            placeholder="Unknown"
                          /></label
                        ><label
                          >Clock provenance {index + 1}<select bind:value={stream.timestamp_basis}
                            ><option value="unknown">Unknown</option><option value="device"
                              >Device clock</option
                            ><option value="GPS">GPS</option><option value="acquisition"
                              >Acquisition</option
                            ><option value="reception">Reception</option><option
                              value="reconstructed">Reconstructed</option
                            ></select
                          ></label
                        >
                      </div>
                    </details>
                    <p class="config-help">
                      The timestamp field supplies event time and is excluded as a separate channel
                      by default. Clear all channel selections to skip all files in this log type.
                    </p>
                    <div class="table-scroll config-field-table">
                      <table>
                        <thead
                          ><tr
                            ><th>Archive</th><th>Source field / sample evidence</th><th
                              >Native type</th
                            ><th>Units</th></tr
                          ></thead
                        ><tbody
                          >{#each stream.fields as field, fieldIndex (fieldIndex)}<tr
                              ><td
                                ><input
                                  type="checkbox"
                                  aria-label={`Include ${field.name} ${index + 1}`}
                                  bind:checked={field.included}
                                /></td
                              ><td
                                >{#if stream.parser_type === 'csv'}<input
                                    aria-label={`Source field name ${field.name} ${index + 1}`}
                                    value={field.name}
                                    required
                                    maxlength="256"
                                    oninput={(event) => {
                                      const previous = field.name;
                                      field.name = event.currentTarget.value;
                                      if (stream.timestamp_field === previous)
                                        stream.timestamp_field = field.name;
                                    }}
                                  />{:else}<strong>{field.path ?? field.name}</strong>{/if}<small
                                  >{field.evidence}</small
                                ><code title={field.examples.join(' · ')}
                                  >{field.examples.join(' · ')}</code
                                ></td
                              ><td
                                ><select
                                  aria-label={`Native type ${field.name} ${index + 1}`}
                                  bind:value={field.value_type}
                                  ><option value="int64">int64</option><option value="uint64"
                                    >uint64</option
                                  ><option value="float64">float64</option><option value="text"
                                    >text</option
                                  >{#if !['int64', 'uint64', 'float64', 'text'].includes(field.value_type)}<option
                                      value={field.value_type}>{field.value_type}</option
                                    >{/if}</select
                                ></td
                              ><td
                                ><input
                                  aria-label={`Units ${field.name} ${index + 1}`}
                                  bind:value={field.units}
                                  placeholder="Unknown · leave empty"
                                /></td
                              ></tr
                            >{/each}</tbody
                        >
                      </table>
                    </div>
                  </details>
                {/if}
                <details class="config-evidence">
                  <summary>Source evidence, warnings and files</summary
                  >{#each stream.warnings as warning, i (i)}<p class="notice warning">
                      {warning}
                    </p>{/each}
                  <ul>
                    {#each stream.sources ?? [stream.source] as path (path)}<li class="mono">
                        {path}
                        {#if (stream.sources?.length ?? 1) > 1 || stream.parser_type === 'unsupported'}
                          <button
                            type="button"
                            class="text-button"
                            aria-label={`Skip ${path}`}
                            onclick={() => (selected = selected.filter((source) => source !== path))}
                            >Skip file</button
                          >
                        {/if}
                      </li>{/each}
                  </ul>
                </details>
              </section>
            {/if}
          {/each}
        </LogTypeTabs>
      </fieldset>
      {#if !includedStreams.length && !unsupported.length}<p class="notice" role="status">
          Select at least one channel in a source to create a configuration.
        </p>{/if}
      {#if requiredChoices.length}<p class="notice warning" role="status">
          Choose the timestamp interpretation for {requiredChoices.length} streams, or explicitly keep
          their event times unknown. All log types are checked, including tabs that are not open.
          <button
            type="button"
            class="text-button"
            onclick={() => (activeType = 'source:' + requiredChoices[0].source)}
            >Review next clock choice</button
          >
        </p>{/if}
      {#if validating}<p class="notice" role="status">
          Validating the generated configuration against the source files…
        </p>{/if}
      {#if preview}
        {#each preview.validation.errors ?? [] as issue, i (i)}<p class="notice error" role="alert">
            {issue}
          </p>{/each}
        <details class="generated-preview">
          <summary
            >Generated TOML and validation details · {preview.validation.valid
              ? 'validated'
              : 'needs changes'}</summary
          >{#each previewWarnings as warning, i (i)}<p class="notice warning">{warning}</p>{/each}
          <pre class="config-preview" aria-label="Generated TOML preview">{preview.toml}</pre>
        </details>
      {/if}
      <div class="configuration-create">
        <div>
          <strong>{filename}</strong>
          <p class="config-help">
            Creates the TOML file in the import root and configures sources with selected channels.
            Existing files are preserved.
          </p>
        </div>
        <button
          type="button"
          class="button primary"
          disabled={saving ||
            !previewCurrent ||
            !preview?.validation.valid ||
            requiredChoices.length > 0 ||
            unsupported.length > 0}
          onclick={save}>{saving ? 'Creating…' : 'Create & use configuration'}</button
        >
      </div>
    {/if}
  {/if}
</section>
