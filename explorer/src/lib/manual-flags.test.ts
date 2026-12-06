import { describe, expect, it } from 'vitest';
import { flagInput, hiddenTargets, overlaps, selectedRange, timestampNs } from './manual-flags';
const input = {
  start: '2022-07-22T03:27:14.106000001Z',
  end: '2022-07-22T03:27:15.106000002Z',
  channels: ['ctd.Temperature'],
  flag: 4 as const,
  reason: ' Fouling ',
  reviewer: ' ',
  expected_revision: 'a'
};
describe('manual interval form and selection', () => {
  it('preserves nanoseconds and explicit system clock offsets exactly', () => {
    expect(timestampNs(input.start).toString()).toBe('1658460434106000001');
    expect(timestampNs('2022-07-21T18:27:14.106000001-09:00')).toBe(timestampNs(input.start));
    expect(flagInput(input)).toMatchObject({
      start: input.start,
      reason: 'Fouling',
      reviewer: null
    });
  });
  it('rejects invalid, inverted, zero length, unbounded or unreasoned edits', () => {
    for (const start of ['2022-02-30T00:00:00Z', '2022-07-22T03:27:14', '999999999999999999999'])
      expect(() => timestampNs(start)).toThrow();
    for (const change of [
      { end: input.start },
      { start: input.end },
      { channels: [] },
      { reason: ' ' }
    ])
      expect(() => flagInput({ ...input, ...change })).toThrow();
  });
  it('uses half open overlap and independent target selections', () => {
    const flag = { start_ns: '10', end_ns: '20' };
    expect(overlaps(flag, '20', '30')).toBe(false);
    expect(overlaps(flag, '19', '30')).toBe(true);
    expect(hiddenTargets(['a', 'b'], ['a'])).toBe(1);
  });
  it('clamps drag bounds and rejects nonfinite or empty selections', () => {
    expect(selectedRange(1658460434106000001n, -10, 20, 0, 10)).toEqual([
      '1658460434106000001',
      '1658460444106000001'
    ]);
    expect(selectedRange(0n, NaN, 1, 0, 10)).toBeNull();
    expect(selectedRange(0n, 20, 30, 0, 10)).toBeNull();
  });
});
