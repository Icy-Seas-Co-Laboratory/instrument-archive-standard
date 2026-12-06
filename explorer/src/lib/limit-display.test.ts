import { describe, it, expect } from 'vitest';
import { limitDisplay } from './limit-display';
import type { ChannelSeries, Observation } from './types';

describe('shared display retention', () => {
  it('bounds stored plots using exact original points and accounts for hidden quality and gaps', () => {
    const rows: Observation[] = Array.from({ length: 3000 }, (_, i) => ({
      value: i,
      units: null,
      native_value: i,
      qc: 2,
      timestamp_ns: String(1767312000000000000n + BigInt(i)),
      record_id: i
    }));
    rows[100].value = 9999;
    rows[101].value = -9999;
    for (let i = 105; i < 125; i++) {
      rows[i].qc = 4;
      rows[i].break_before = true;
    }
    rows[200].data_gap = true;
    const series: ChannelSeries = {
      channel: 'temperature',
      units: null,
      rows,
      total_points: 100000,
      returned_points: 3000,
      downsampled: true,
      omitted_anomalies: 5
    };
    const bounded = limitDisplay(series, 160);
    expect(bounded.rows.length).toBeLessThanOrEqual(160);
    expect(Math.max(...bounded.rows.map((r) => r.value as number))).toBe(9999);
    expect(Math.min(...bounded.rows.map((r) => r.value as number))).toBe(-9999);
    expect(bounded.omitted_anomalies).toBeGreaterThan(5);
    // Quality-run breaks remain breaks, but must not become invented gaps.
    expect(bounded.gaps_omitted).toBe(1);
    for (const point of bounded.rows)
      expect(rows.find((r) => r.record_id === point.record_id)?.timestamp_ns).toBe(
        point.timestamp_ns
      );
    const after = bounded.rows.find((row) => (row.record_id as number) > 124)!;
    expect(after.break_before).toBe(true);
    expect(bounded.total_points).toBe(100000);
  });
});
