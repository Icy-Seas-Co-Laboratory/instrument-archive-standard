import type { ChannelSeries, Observation } from './types';
export function accepts(row: Observation, filter: string): boolean {
  const qc = row.display_qc ?? row.qc;
  return (
    filter === 'all' || (filter === 'accepted' && (qc === 1 || qc === 2)) || String(qc) === filter
  );
}
export function plotData(
  series: ChannelSeries,
  origin: bigint,
  native: boolean,
  filter: string,
  highlight: boolean
) {
  const mixedUnits =
    new Set(
      series.rows
        .filter((row) => (native ? row.native_value : row.value) != null)
        .map((row) => (native ? row.native_units : row.units))
    ).size > 1;
  const x: number[] = [],
    y: (number | null)[] = [],
    suspect: (number | null)[] = [],
    fail: (number | null)[] = [],
    points: (Observation | null)[] = [];
  for (const row of series.rows) {
    const instant = row.event_time_ns ?? row.timestamp_ns;
    if (instant == null) continue;
    const t = Number(BigInt(instant) - origin) / 1e9;
    if (row.break_before && x.length) {
      x.push(t > x[x.length - 1] ? (t + x[x.length - 1]) / 2 : t);
      y.push(null);
      suspect.push(null);
      fail.push(null);
      points.push(null);
    }
    const value = native ? row.native_value : row.value;
    const numeric =
      !mixedUnits &&
      accepts(row, filter) &&
      (native || (row.status !== 'unavailable' && row.status !== 'stale')) &&
      typeof value === 'number' &&
      Number.isFinite(value)
        ? value
        : null;
    x.push(t);
    y.push(numeric);
    const qc = row.display_qc ?? row.qc;
    suspect.push(highlight && qc === 3 ? numeric : null);
    fail.push(highlight && qc === 4 ? numeric : null);
    points.push(row);
  }
  return { x, y, suspect, fail, points };
}
