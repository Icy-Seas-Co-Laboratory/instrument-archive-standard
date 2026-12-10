<script lang="ts">
  import { onMount } from 'svelte';
  import uPlot from 'uplot';
  import 'uplot/dist/uPlot.min.css';
  import type { ChannelSeries, Observation } from '$lib/types';
  import { quality, shown, utc } from '$lib/format';
  import { plotData, accepts } from '$lib/plot-data';
  import { selectedRange, timestampNs } from '$lib/manual-flags';
  let {
    series,
    originNs,
    native = false,
    filter = 'all',
    highlight = true,
    flagMode = false,
    draftRange,
    queryRange,
    oninspect,
    onrange
  }: {
    series: ChannelSeries;
    originNs: string;
    native?: boolean;
    filter?: string;
    highlight?: boolean;
    flagMode?: boolean;
    draftRange?: { start: string; end: string };
    queryRange?: { start?: string; end?: string };
    oninspect: (row: Observation) => void;
    onrange: (start: string, end: string) => void;
  } = $props();
  let container: HTMLDivElement, plot: uPlot | undefined;
  let hover = $state<Observation | null>(null),
    visible = $state(true);
  let points: (Observation | null)[] = [];
  let exactIntegers = $derived(
    series.rows.some(
      (row) => (native ? row.native_value_encoding : row.value_encoding) === 'decimal_integer'
    )
  );
  let displayUnits = $derived([
    ...new Set(
      series.rows
        .filter((row) => (native ? row.native_value : row.value) != null)
        .map((row) => (native ? row.native_units : row.units))
    )
  ]);
  function draw() {
    if (!container) return;
    plot?.destroy();
    const rows = series.rows.filter((row) => row.timestamp_ns != null);
    const origin = BigInt(originNs);
    const {
      x,
      y,
      suspect,
      fail,
      points: nextPoints
    } = plotData(series, origin, native, filter, highlight);
    points = nextPoints;
    let emptyRange: [number, number] | undefined;
    if (!x.length && queryRange?.start && queryRange.end) {
      try {
        const a = Number(timestampNs(queryRange.start) - origin) / 1e9;
        const b = Number(timestampNs(queryRange.end) - origin) / 1e9;
        if (b > a) emptyRange = [a, b];
      } catch {
        /* timestamps are authoritatively validated by IAS */
      }
    }
    const opts: uPlot.Options = {
      width: Math.max(280, container.clientWidth),
      height: 230,
      padding: [18, 18, 0, 0],
      cursor: {
        sync: { key: flagMode ? `ias-flag-${series.channel}` : 'ias-time', scales: ['x', null] },
        drag: { x: true, y: false, setScale: false }
      },
      scales: {
        x: {
          time: false,
          ...(emptyRange ? { range: emptyRange } : {}),
          ...(x.length === 1 ? { range: [x[0] - 0.5, x[0] + 0.5] as [number, number] } : {})
        },
        y: { auto: true }
      },
      legend: { show: false },
      axes: [
        {
          space: 105,
          stroke: '#647786',
          grid: { show: false },
          ticks: { stroke: '#dce4e8' },
          font: '10px ui-monospace, monospace',
          values: (_u, ticks) =>
            ticks.map((t) =>
              new Date(Number(origin / 1000000n) + t * 1000).toISOString().slice(11, 23)
            )
        },
        {
          stroke: '#647786',
          size: 65,
          grid: { stroke: '#e8edef', width: 1 },
          ticks: { show: false },
          font: '10px ui-monospace, monospace'
        }
      ],
      series: [
        {},
        {
          label: series.display_name ?? series.channel,
          stroke: '#147d91',
          width: 1.5,
          spanGaps: false,
          show: visible,
          points: { show: rows.length < 3, size: 5 }
        },
        {
          label: '△ Suspect',
          stroke: '#b77915',
          width: 0,
          spanGaps: false,
          show: visible,
          points: { show: true, size: 8, fill: '#fff5d6' }
        },
        {
          label: '× Fail',
          stroke: '#bf4857',
          width: 0,
          spanGaps: false,
          show: visible,
          points: { show: true, size: 8, fill: '#bf4857' }
        }
      ],
      hooks: {
        drawClear: [
          (u) => {
            const bands = (series.manual_flags ?? [])
              .filter((f) => f.active && f.channels.includes(series.channel))
              .map((f) => ({ start: f.start_ns, end: f.end_ns, flag: f.flag, draft: false }));
            if (draftRange) {
              // A draft is display state only; backend validation and flagging occur on save/retrieval.
              try {
                bands.push({
                  start: timestampNs(draftRange.start).toString(),
                  end: timestampNs(draftRange.end).toString(),
                  flag: 3,
                  draft: true
                });
              } catch {
                /* incomplete form */
              }
            }
            const ctx = u.ctx;
            ctx.save();
            ctx.beginPath();
            ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
            ctx.clip();
            for (const band of bands) {
              const left = u.valToPos(Number(BigInt(band.start) - origin) / 1e9, 'x', true);
              const right = u.valToPos(Number(BigInt(band.end) - origin) / 1e9, 'x', true);
              if (!Number.isFinite(left) || !Number.isFinite(right)) continue;
              ctx.fillStyle = band.draft
                ? '#147d9120'
                : band.flag === 4
                  ? '#bf485722'
                  : '#b7791525';
              ctx.fillRect(left, u.bbox.top, right - left, u.bbox.height);
              if (band.draft) {
                ctx.strokeStyle = '#147d91';
                ctx.setLineDash([5, 4]);
                ctx.strokeRect(left, u.bbox.top, right - left, u.bbox.height);
              }
            }
            ctx.restore();
          }
        ],
        setCursor: [
          (u) => {
            const i = u.cursor.idx;
            const point = i == null ? null : points[i];
            hover = point && accepts(point, filter) && visible ? point : null;
          }
        ],
        setSelect: [
          (u) => {
            if (u.select.width > 3) {
              const range = selectedRange(
                origin,
                u.posToVal(u.select.left, 'x'),
                u.posToVal(u.select.left + u.select.width, 'x'),
                u.scales.x.min!,
                u.scales.x.max!
              );
              if (range) onrange(utc(range[0]), utc(range[1]));
            }
          }
        ]
      }
    };
    plot = new uPlot(opts, [x, y, suspect, fail], container);
    const inspect = () => {
      const idx = plot?.cursor.idx;
      if (!flagMode && idx != null && points[idx]) oninspect(points[idx]!);
    };
    plot.over.addEventListener('click', inspect);
  }
  onMount(() => {
    draw();
    const observer = new ResizeObserver(() =>
      plot?.setSize({ width: Math.max(280, container.clientWidth), height: 230 })
    );
    observer.observe(container);
    return () => {
      observer.disconnect();
      plot?.destroy();
    };
  });
  $effect(draw);
</script>

<section class="plot-panel" aria-label={`Plot ${series.channel}`}>
  <div class="plot-heading">
    <label
      ><input type="checkbox" bind:checked={visible} /> <span class="line-key"></span><strong
        >{series.display_name ?? series.channel}</strong
      ></label
    ><span class="unit-tag"
      >{displayUnits.length > 1
        ? 'Mixed historical units'
        : (displayUnits[0] ?? 'Units unknown')}</span
    ><span class="muted"
      >{series.returned_points.toLocaleString()} / {series.total_points.toLocaleString()} points</span
    >
  </div>
  {#if displayUnits.length > 1}<p class="notice warning">
      Units change across archived configurations. Line plotting is unavailable for this range;
      narrow the range or inspect the exact units in the observation browser and CSV.
    </p>{/if}
  {#if exactIntegers}<p class="notice warning">
      Some integer observations exceed JavaScript’s safe numeric range. Their exact decimal values
      remain available in the observation browser and CSV; those observations are left as gaps in
      the plot.
    </p>{/if}
  {#if series.manual_flags?.length}<p class="plot-note" aria-label="Manual flag bands">
      Shaded periods: suspect (amber), fail (red) · {series.manual_flags.length} interval(s) · archive
      system time. {#if series.manual_flags_revision}<span title={series.manual_flags_revision}
          >Revision {series.manual_flags_revision.slice(0, 12)}</span
        >{/if}
    </p>{/if}
  <div bind:this={container} class="plot-canvas"></div>
  <div class="plot-readout">
    <span
      >{hover
        ? utc(hover.event_time_ns ?? hover.timestamp_ns)
        : flagMode
          ? 'Drag to select a manual flag period · No zoom in flag mode'
          : 'Hover to inspect · Drag to zoom · Use arrows to pan'}</span
    >{#if hover}{@const qc = hover.display_qc ?? hover.qc}<strong
        >{shown(native ? hover.native_value : hover.value)}
        {(native ? hover.native_units : hover.units) ?? ''}</strong
      ><span class:bad={qc === 4}>{qc ? `${qc} · ${quality[qc]}` : hover.status}</span><button
        class="text-button"
        onclick={() => hover && oninspect(hover)}>Inspect observation</button
      >{/if}
  </div>
  {#if series.downsampled}<p class="plot-note">
      Overview of {series.total_points.toLocaleString()} observations — zoom for detail. Extrema and selected
      quality and gap markers are shown.{#if series.omitted_anomalies || series.gaps_omitted}
        {series.omitted_anomalies} quality observations{series.gaps_omitted
          ? ` and ${series.gaps_omitted} gap markers`
          : ''} omitted. Zoom in to inspect.{/if} CSV retains full requested resolution.
    </p>{/if}
</section>
