import { describe, it, expect } from 'vitest';
import { plotData } from './plot-data';
import type { ChannelSeries, Observation } from './types';
const row = (ns: string, value: unknown, qc: Observation['qc'] = 1): Observation => ({
  timestamp_ns: ns,
  value,
  qc,
  units: '°C',
  native_value: 1000,
  native_units: 'count'
});
const series = (rows: Observation[]): ChannelSeries => ({
  channel: 'temperature',
  units: '°C',
  rows,
  total_points: rows.length,
  returned_points: rows.length,
  downsampled: false,
  omitted_anomalies: 0,
  gaps_omitted: 0
});
describe('chart boundary', () => {
  it('preserves nanosecond differences until coordinate conversion', () =>
    expect(
      plotData(series([row('1767312000000000001', 1)]), 1767312000000000000n, false, 'all', true).x
    ).toEqual([1e-9]));
  it('plots latest observations at their actual event times', () =>
    expect(
      plotData(
        series([{ ...row('2000000000', 1), event_time_ns: '1000000000' }]),
        0n,
        false,
        'all',
        true
      ).x
    ).toEqual([1]));
  it('leaves a gap at rejected and missing observations', () =>
    expect(
      plotData(
        series([row('0', 1), row('1', 4, 4), row('2', null, 9), row('3', 2)]),
        0n,
        false,
        'accepted',
        true
      ).y
    ).toEqual([1, null, null, 2]));
  it('inserts a gap at omitted anomalies and backend gap boundaries', () => {
    const data = plotData(
      series([row('0', 1), { ...row('1000000000', 2), break_before: true }]),
      0n,
      false,
      'all',
      true
    );
    expect(data.y).toEqual([1, null, 2]);
  });
  it('retains QC anomaly markers and uses native values without recalibration', () => {
    const data = plotData(series([row('0', 4, 4)]), 0n, true, 'all', true);
    expect(data.y).toEqual([1000]);
    expect(data.fail).toEqual([1000]);
  });
  it('does not draw unavailable evaluated values or arrays as scalar samples', () => {
    const data = plotData(
      series([{ ...row('0', 4), status: 'unavailable' }, row('1', [1, 2])]),
      0n,
      false,
      'all',
      true
    );
    expect(data.y).toEqual([null, null]);
  });
  it('does not combine quantities whose archived units changed', () =>
    expect(
      plotData(series([row('0', 1), { ...row('1', 2), units: 'K' }]), 0n, false, 'all', true).y
    ).toEqual([null, null]));
});
