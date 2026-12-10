<script lang="ts">
  import { api } from '$lib/api';
  import { errorMessage, quality, shown, utc } from '$lib/format';
  import type { Observation, ObservationPage, QueryRequest } from '$lib/types';

  let {
    archiveId,
    query,
    filter = 'all',
    native = false,
    oninspect
  }: {
    archiveId: string;
    query: QueryRequest;
    filter?: string;
    native?: boolean;
    oninspect: (row: Observation, channel: string) => void;
  } = $props();
  let channel = $state('');
  let pageSize = $state(100);
  let page = $state<ObservationPage | null>(null);
  let pageIndex = $state(0);
  let cursors = $state<(string | undefined)[]>([undefined]);
  let busy = $state(false);
  let error = $state('');
  let cancelled = $state(false);
  let controller: AbortController | undefined;
  let generation = 0;
  let currentQuery: QueryRequest;
  const selectionKey = $derived(
    JSON.stringify([archiveId, { ...query, channels: [channel] }, filter, pageSize])
  );

  $effect(() => {
    if (!query.channels.includes(channel)) channel = query.channels[0] ?? '';
  });
  $effect(() => {
    const [id, selection, qc, size] = JSON.parse(selectionKey) as [
      string,
      QueryRequest,
      string,
      number
    ];
    currentQuery = selection;
    pageIndex = 0;
    cursors = [undefined];
    page = null;
    if (selection.channels[0]) void loadPage(0, undefined, selection, size, qc, id);
    return () => controller?.abort();
  });

  async function loadPage(
    index: number,
    cursor: string | undefined,
    selection = currentQuery,
    size = pageSize,
    qc = filter,
    id = archiveId
  ) {
    controller?.abort();
    const active = new AbortController();
    controller = active;
    const request = ++generation;
    busy = true;
    cancelled = false;
    error = '';
    try {
      const result = await api.observationPage(id, selection, size, cursor, qc, active.signal);
      if (request !== generation || active.signal.aborted) return;
      page = result;
      pageIndex = index;
      if (result.next_cursor) cursors[index + 1] = result.next_cursor;
    } catch (e) {
      if (!active.signal.aborted && request === generation) error = errorMessage(e);
    } finally {
      if (request === generation) busy = false;
    }
  }
  function cancelPage() {
    controller?.abort();
    generation++;
    busy = false;
    cancelled = true;
  }
</script>

<details class="observation-table" open>
  <summary
    >Observation browser <span class="muted"
      >Full-resolution records, independent of the plot overview</span
    ></summary
  >
  <div class="browser-controls">
    <label
      >Browse channel<select aria-label="Browse channel" bind:value={channel}>
        {#each query.channels as key (key)}<option value={key}
            >{query.analysis?.channels[key]?.display_name ?? key}</option
          >{/each}
      </select></label
    >
    <label
      >Rows per page<select aria-label="Rows per page" bind:value={pageSize}>
        <option value={100}>100</option><option value={250}>250</option><option value={1000}
          >1,000</option
        >
      </select></label
    >
    <button
      class="button"
      disabled={busy || pageIndex === 0}
      onclick={() => loadPage(pageIndex - 1, cursors[pageIndex - 1])}>Previous page</button
    >
    {#if pageIndex > 0 || error}<button
        class="button"
        disabled={busy}
        onclick={() => {
          cursors = [undefined];
          void loadPage(0, undefined);
        }}>First page</button
      >{/if}
    <span>Page {pageIndex + 1}</span>
    <button
      class="button"
      disabled={busy || !page?.has_more}
      onclick={() => loadPage(pageIndex + 1, page?.next_cursor ?? undefined)}>Next page</button
    >
  </div>
  {#if busy}<p role="status" class="notice">
      Loading full-resolution observations… <button onclick={cancelPage}>Cancel page</button>
    </p>{/if}
  {#if cancelled}<p role="status" class="notice">
      Page loading cancelled. <button onclick={() => loadPage(pageIndex, cursors[pageIndex])}
        >Reload page</button
      >
    </p>{/if}
  {#if error}<div role="alert" class="notice error">
      {error}<button onclick={() => loadPage(pageIndex, cursors[pageIndex])}>Retry page</button>
    </div>{/if}
  {#if query.mode === 'series'}<p class="muted">
      Exact requested grid: {query.step_seconds ?? 1} seconds. Display reduction does not change this
      interval.
    </p>{/if}
  <div class="table-scroll" aria-busy={busy}>
    <table>
      <thead
        ><tr
          ><th>Channel</th><th>Event / evaluation time · UTC</th><th>Value</th><th>Quality</th><th
            >Method / status</th
          ><th></th></tr
        ></thead
      >
      <tbody>
        {#each page?.rows ?? [] as row, index (index)}
          {@const raw =
            native &&
            !query.analysis?.transformations?.some(
              (step) => step.output === (page?.channel ?? channel)
            )}
          {@const qc = row.display_qc ?? row.qc}
          <tr>
            <td
              >{query.analysis?.channels[page?.channel ?? channel]?.display_name ??
                page?.channel ??
                channel}</td
            ><td class="mono">{utc(row.event_time_ns ?? row.timestamp_ns)}</td>
            <td
              >{shown(raw ? row.native_value : row.value)}
              {(raw ? row.native_units : row.units) ?? ''}</td
            >
            <td>{qc == null ? '∅ Unavailable' : `${qc} · ${quality[qc]}`}</td>
            <td>{row.method ?? 'native'} / {row.status ?? 'observed'}</td>
            <td
              ><button
                class="text-button"
                disabled={busy}
                aria-label={`Inspect observation ${page?.channel ?? channel} ${row.timestamp_ns}`}
                onclick={() => oninspect(row, page?.channel ?? channel)}>Inspect ↗</button
              ></td
            >
          </tr>{/each}
      </tbody>
    </table>
  </div>
  {#if page && !page.rows.length && !busy}<p class="notice">
      No observations match this channel, range, and quality filter.
    </p>{/if}
</details>

<style>
  .browser-controls {
    display: flex;
    align-items: end;
    gap: 12px;
    flex-wrap: wrap;
    margin: 16px 0;
  }
  label {
    display: grid;
    gap: 6px;
    min-width: 0;
  }
  select {
    max-width: 100%;
  }
  .browser-controls > span {
    align-self: center;
  }
  @media (max-width: 700px) {
    .browser-controls label {
      width: 100%;
    }
  }
</style>
