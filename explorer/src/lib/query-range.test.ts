import { describe, expect, it } from 'vitest';
import { initialRange } from './query-range';

describe('automatic archive preview', () => {
  it('bounds long deployments without losing nanosecond precision', () => {
    expect(
      initialRange([
        { count: 10, start_ns: '1658448610404891010', end_ns: '1658556439363989830' },
        { count: 0, start_ns: null, end_ns: null }
      ])
    ).toEqual({ start: '1658448610404891010', end: '1658448670404891010' });
  });
  it('keeps short and unknown coverage unchanged', () => {
    expect(initialRange([{ count: 2, start_ns: '0', end_ns: '300000000000' }])).toBeNull();
    expect(initialRange([])).toBeNull();
  });
});
