<script lang="ts">
  import { onMount } from 'svelte';
  import uPlot from 'uplot';
  import 'uplot/dist/uPlot.min.css';
  import type { ChannelSeries, Observation } from '$lib/types';
  import { quality, shown, utc } from '$lib/format';
  import { plotData, accepts } from '$lib/plot-data';
  let {
    series,
    originNs,
    native = false,
    filter = 'all',
    highlight = true,
    oninspect,
    onrange
  }: {
    series: ChannelSeries;
    originNs: string;
    native?: boolean;
    filter?: string;
    highlight?: boolean;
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
    const opts: uPlot.Options = {
      width: Math.max(280, container.clientWidth),
      height: 230,
      padding: [18, 18, 0, 0],
      cursor: {
        sync: { key: 'tas-time', scales: ['x', null] },
        drag: { x: true, y: false, setScale: false }
      },
      scales: {
        x: {
          time: false,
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
          label: series.channel,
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
              const left = u.posToVal(u.select.left, 'x'),
                right = u.posToVal(u.select.left + u.select.width, 'x');
              onrange(
                utc((origin + BigInt(Math.round(left * 1e9))).toString()),
                utc((origin + BigInt(Math.round(right * 1e9))).toString())
              );
            }
          }
        ]
      }
    };
    plot = new uPlot(opts, [x, y, suspect, fail], container);
    const inspect = () => {
      const idx = plot?.cursor.idx;
      if (idx != null && points[idx]) oninspect(points[idx]!);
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
        >{series.channel}</strong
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
  <div bind:this={container} class="plot-canvas"></div>
  <div class="plot-readout">
    <span
      >{hover
        ? utc(hover.event_time_ns ?? hover.timestamp_ns)
        : 'Hover to inspect · Drag to zoom · Use arrows to pan'}</span
    >{#if hover}<strong
        >{shown(native ? hover.native_value : hover.value)}
        {(native ? hover.native_units : hover.units) ?? ''}</strong
      ><span class:bad={hover.qc === 4}
        >{hover.qc ? `${hover.qc} · ${quality[hover.qc]}` : hover.status}</span
      ><button class="text-button" onclick={() => hover && oninspect(hover)}
        >Inspect observation</button
      >{/if}
  </div>
  {#if series.downsampled}<p class="plot-note">
      Resolution limited on server · extrema, quality flags and gap boundaries retained where
      possible.{#if series.omitted_anomalies || series.gaps_omitted}
        {series.omitted_anomalies} quality observations{series.gaps_omitted
          ? ` and ${series.gaps_omitted} gaps`
          : ''} omitted. Zoom in to inspect.{/if} CSV retains full requested resolution.
    </p>{/if}
</section>
