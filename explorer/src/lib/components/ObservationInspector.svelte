<script lang="ts">
  import { api } from '$lib/api';
  import type { Channel, Observation, RecordPreview } from '$lib/types';
  import { errorMessage, quality, shown, utc } from '$lib/format';
  let {
    row,
    channel,
    archiveId,
    qcSource,
    onclose
  }: {
    row: Observation;
    channel: Channel;
    archiveId: string;
    qcSource?: string;
    onclose: () => void;
  } = $props();
  let record = $state<RecordPreview | null>(null),
    loading = $state(false),
    error = $state(''),
    sourceIndex = $state(0);
  $effect(() => {
    if (row) {
      record = null;
      error = '';
      sourceIndex = 0;
    }
  });
  let policy = $derived(
    row.processing_policy ?? row.source_policies?.[sourceIndex]?.processing_policy
  );
  async function loadRecord() {
    const ref = row.source_records?.[sourceIndex] ?? row;
    if (!ref.segment_uuid || ref.record_id == null) return;
    loading = true;
    try {
      record = await api.record(archiveId, channel.stream_key, ref.segment_uuid, ref.record_id);
    } catch (e) {
      error = errorMessage(e);
    } finally {
      loading = false;
    }
  }
  function payload(value: RecordPreview) {
    try {
      const decoded = atob(value.native_payload);
      const bytes = Uint8Array.from(decoded, (c) => c.charCodeAt(0));
      const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
      return Array.from(text).some((c) => {
        const code = c.charCodeAt(0);
        return code < 9 || (code > 13 && code < 32);
      })
        ? Array.from(bytes.slice(0, 256), (b) => b.toString(16).padStart(2, '0')).join(' ')
        : text;
    } catch {
      return value.native_payload;
    }
  }
</script>

<aside class="inspector" aria-label="Observation inspector">
  <div class="section-heading">
    <div class="eyebrow">OBSERVATION INSPECTOR</div>
    <button class="icon-button" aria-label="Close inspector" onclick={onclose}>×</button>
  </div>
  <h3>{channel.key}</h3>
  <div class="observation-value">
    {shown(row.value)} <small>{row.units ?? 'Units unknown'}</small>
  </div>
  <span class="status-badge"
    >{row.calibration_revision && row.status === 'observed'
      ? 'calibrated observation'
      : (row.status ?? 'observed')} · {row.method ?? 'native'}</span
  >
  <dl class="detail-list">
    <div>
      <dt>{row.event_time_ns ? 'Event time' : 'Evaluation time'} · UTC</dt>
      <dd class="mono">{utc(row.event_time_ns ?? row.timestamp_ns)}</dd>
    </div>
    {#if row.event_time_ns && row.event_time_ns !== row.timestamp_ns}<div>
        <dt>Evaluation time · UTC</dt>
        <dd class="mono">{utc(row.timestamp_ns)}</dd>
      </div>{/if}
    <div>
      <dt>Reception time · UTC</dt>
      <dd class="mono">{utc(row.receive_time_ns)}</dd>
    </div>
    <div>
      <dt>Native value</dt>
      <dd>{shown(row.native_value)} {row.native_units ?? ''}</dd>
    </div>
    <div>
      <dt>Calibration</dt>
      <dd>
        {policy ? (policy.calibration?.method ?? 'Unconfigured') : 'Policy unavailable'}<br
        />{row.calibration_revision ?? policy?.calibration?.revision ?? 'Revision unavailable'}
      </dd>
    </div>
    <div>
      <dt>Aggregate quality</dt>
      <dd>{row.qc == null ? 'Unavailable' : `${row.qc} · ${quality[row.qc]}`}</dd>
    </div>
    {#if row.analysis_profile_digest}<div>
        <dt>Retrieval analysis</dt>
        <dd class="mono">{row.analysis_profile_digest}</dd>
      </div>
      <div>
        <dt>Original source quality</dt>
        <dd>
          {row.source_qc == null ? 'Unavailable' : `${row.source_qc} · ${quality[row.source_qc]}`}
        </dd>
      </div>
      <div>
        <dt>Processed output quality</dt>
        <dd>
          {row.output_qc == null ? 'Unavailable' : `${row.output_qc} · ${quality[row.output_qc]}`}
        </dd>
      </div>{/if}
    <div>
      <dt>QC evaluation</dt>
      <dd>
        {row.qc_evaluation_state ?? 'Evaluated by TAS temporal policy; inspect source observations'}
      </dd>
    </div>
    {#if row.reason}<div>
        <dt>Diagnostic</dt>
        <dd>{row.reason}</dd>
      </div>{/if}{#if row.age_seconds != null}<div>
        <dt>Age at requested timestamp</dt>
        <dd>{row.age_seconds} seconds</dd>
      </div>{/if}
  </dl>
  {#if row.manual_flags?.length || row.source_manual_flags?.length}<section
      aria-label="Manual quality evidence"
    >
      <h4>Manual quality evidence</h4>
      <p class="muted">
        Original archived quality: {row.original_qc == null
          ? 'Unavailable'
          : `${row.original_qc} · ${quality[row.original_qc]}`}. Manual decisions are applied by
        retrieval; source records remain preserved.
      </p>
      {#each [{ title: 'Evaluation time intervals', flags: row.manual_flags ?? [] }, { title: 'Contributing source intervals', flags: row.source_manual_flags ?? [] }] as group (group.title)}
        {#if group.flags.length}<h5>{group.title}</h5>
          {#each group.flags as flag (flag.id)}<div class="notice">
              <strong>{flag.flag} · {quality[flag.flag]}</strong>
              <p>{flag.reason}</p>
              <small class="mono">{utc(flag.start_ns)} → {utc(flag.end_ns)} (exclusive)</small>
              <p>{flag.reviewer ?? 'Reviewer not supplied'} · {flag.id}</p>
            </div>{/each}{/if}
      {/each}
    </section>{/if}
  {#if row.analysis_profile_digest}<details open>
      <summary>Analysis context and output tests</summary>
      <pre>{JSON.stringify(
          {
            context: row.analysis_context,
            source_qc_results: row.source_qc_results,
            output_qc_results: row.output_qc_results
          },
          null,
          2
        )}</pre>
    </details>{/if}
  {#if row.status === 'interpolated' || row.status === 'held'}<div class="notice warning">
      <strong>{row.status === 'interpolated' ? 'Interpolated estimate' : 'Held value'}</strong>
      <p>This is a temporal evaluation. Supporting archived observations:</p>
      {#each row.source_timestamps_ns ?? [] as timestamp, i (i)}<p class="mono">
          {utc(timestamp)}
        </p>{/each}
    </div>{/if}
  <p class="notice">
    QC source: {policy?.qc_source ?? qcSource ?? 'Unavailable'}{#if policy?.config_digest}<br
      />Frozen configuration: <span class="mono">{policy.config_digest}</span>{/if}
  </p>
  <details open>
    <summary>Individual QC test results</summary>
    <pre>{JSON.stringify(
        row.qc_results ?? {
          note: 'Inspect supporting source observations for individual QC tests.'
        },
        null,
        2
      )}</pre>
  </details>
  <details>
    <summary>Frozen source QC policy</summary>
    <pre>{JSON.stringify(
        policy?.qc ?? {
          note: 'Frozen QC policy unavailable; inspect source configuration identity.'
        },
        null,
        2
      )}</pre>
  </details>
  <details>
    <summary>Source record identity</summary>
    <pre>{JSON.stringify(
        row.source_records ?? {
          segment_uuid: row.segment_uuid,
          record_id: row.record_id,
          sample_id: row.sample_id,
          config_digest: row.config_digest
        },
        null,
        2
      )}</pre>
  </details>
  {#if row.source_records?.length}<label
      >Source observation<select bind:value={sourceIndex} onchange={() => (record = null)}
        >{#each row.source_records as reference, i (i)}<option value={i}
            >{i + 1} · {utc(row.source_timestamps_ns?.[i])} · record {reference.record_id ??
              'unknown'}</option
          >{/each}</select
      ></label
    >{/if}
  <button
    class="button full"
    onclick={loadRecord}
    disabled={loading || !(row.source_records?.[0]?.segment_uuid ?? row.segment_uuid)}
    >{loading ? 'Reading source…' : 'Inspect raw / decoded record'}</button
  >{#if error}<p class="notice error" role="alert">{error}</p>{/if}{#if record}<h4>
      Original payload preview
    </h4>
    {#if record.payload_truncated}<p class="notice warning">
        Showing a bounded prefix of {String(record.payload_size_bytes)} source bytes.
      </p>{/if}
    <pre>{payload(record)}</pre>
    <h4>Decoded record</h4>
    <pre>{JSON.stringify(record, null, 2)}</pre>{/if}
</aside>
