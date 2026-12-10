import type { ChannelSeries, Observation } from './types';

const valueOf = (row: Observation) => ('display_value' in row ? row.display_value : row.value);
const qualityOf = (row: Observation) => row.display_qc ?? row.qc;
const anomaly = (row: Observation) => {
  const qc = qualityOf(row);
  return (
    qc === 3 ||
    qc === 4 ||
    qc === 9 ||
    valueOf(row) == null ||
    (row.display_basis !== 'stored_raw' && row.usable === false)
  );
};

/** Bound already-reduced display rows as channels are added. No values are averaged. */
export function limitDisplay(series: ChannelSeries, budget: number): ChannelSeries {
  if (series.rows.length <= budget) return series;
  const source = series.rows;
  const bucketCount = Math.max(1, Math.floor(budget / 6));
  const buckets: Record<string, number>[] = [];
  source.forEach((row, index) => {
    const bucket = Math.min(bucketCount - 1, Math.floor((index * bucketCount) / source.length));
    const candidates = (buckets[bucket] ??= {});
    candidates.first ??= index;
    candidates.last = index;
    const value = valueOf(row);
    if (typeof value === 'number' && Number.isFinite(value)) {
      if (candidates.min == null || value < (valueOf(source[candidates.min]) as number))
        candidates.min = index;
      if (candidates.max == null || value > (valueOf(source[candidates.max]) as number))
        candidates.max = index;
    }
    if (anomaly(row)) candidates.anomaly ??= index;
    if (row.data_gap || row.break_before) candidates.gap ??= index;
  });
  const selected = new Set(buckets.flatMap((bucket) => Object.values(bucket)));
  const indexes = [...selected].sort((a, b) => a - b);
  let previous = -1;
  const rows = indexes.map((index) => {
    let broken = previous < 0;
    for (let between = previous + 1; between <= index; between++) {
      const row = source[between];
      if (row.break_before || row.data_gap || anomaly(row)) broken = true;
      if (
        between > 0 &&
        (qualityOf(source[between - 1]) !== qualityOf(row) ||
          source[between - 1].config_digest !== row.config_digest)
      )
        broken = true;
    }
    previous = index;
    return { ...source[index], break_before: broken || !!source[index].break_before };
  });
  const omitted = source.filter((row, index) => !selected.has(index) && anomaly(row)).length;
  const gaps = source.filter(
    (row, index) => index > 0 && !selected.has(index) && row.data_gap
  ).length;
  return {
    ...series,
    rows,
    returned_points: rows.length,
    downsampled: true,
    omitted_anomalies: (series.omitted_anomalies ?? 0) + omitted,
    gaps_omitted: (series.gaps_omitted ?? 0) + gaps
  };
}
